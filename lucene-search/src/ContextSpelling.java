import java.text.Normalizer;
import java.util.*;
import org.apache.lucene.analysis.*;
import org.apache.lucene.analysis.tokenattributes.CharTermAttribute;
import org.apache.lucene.index.*;
import org.apache.lucene.search.*;
import org.apache.lucene.util.BytesRef;
import org.apache.lucene.queryparser.classic.MultiFieldQueryParser;
import org.apache.lucene.queryparser.classic.QueryParser;

/** Conservative corpus-based corrections. Bigram evidence distinguishes real-word typos. */
final class ContextSpelling {
    static final double MIN_SCORE_GAIN = 1.8;
    static final java.util.regex.Pattern MARKS = java.util.regex.Pattern.compile("\\p{M}+");
    static final Map<IndexReader, Lexicon> CACHE = Collections.synchronizedMap(new WeakHashMap<>());
    static String fold(String text) {
        return MARKS.matcher(Normalizer.normalize(text.toLowerCase(Locale.ROOT), Normalizer.Form.NFD))
            .replaceAll("").replace('đ', 'd');
    }
    static final class Word {
        final String text;
        final int frequency;
        Word(String text, int frequency) { this.text = text; this.frequency = frequency; }
    }
    static final class Lexicon {
        final Map<String,List<Word>> variants = new HashMap<>();
        Lexicon(IndexReader reader) throws Exception {
            Map<String,Integer> counts = new HashMap<>();
            for (String field : List.of("title_exact", "content_exact", "desc_exact")) {
                Terms terms = MultiTerms.getTerms(reader, field);
                if (terms == null) continue;
                TermsEnum iterator = terms.iterator(); BytesRef term;
                while ((term = iterator.next()) != null) counts.merge(term.utf8ToString(), iterator.docFreq(), Math::max);
            }
            for (var entry : counts.entrySet()) {
                List<Word> list = variants.computeIfAbsent(fold(entry.getKey()), k -> new ArrayList<>());
                list.add(new Word(entry.getKey(), entry.getValue()));
            }
            for (List<Word> list : variants.values()) {
                list.sort(Comparator.<Word>comparingInt(w -> -w.frequency).thenComparing(w -> w.text));
                if (list.size() > 3) list.subList(3, list.size()).clear();
            }
        }
    }
    static List<String> tokens(String text, Analyzer analyzer) throws Exception {
        List<String> result = new ArrayList<>();
        try (TokenStream stream = analyzer.tokenStream("title_exact", HustSearch.nfc(text))) {
            var term = stream.addAttribute(CharTermAttribute.class);
            stream.reset();
            while (stream.incrementToken()) result.add(term.toString());
            stream.end();
        }
        return result;
    }
    static final class Choice {
        final String text;
        final double cost;
        final int frequency;
        Choice(String text, double cost, int frequency) { this.text = text; this.cost = cost; this.frequency = frequency; }
    }
    static final class Sequence {
        final List<String> words;
        final double score;
        Sequence(List<String> words, double score) { this.words = words; this.score = score; }
    }
    static int frequency(IndexReader reader, String text) throws Exception {
        return reader.docFreq(new Term("spell_context", text));
    }
    static int phraseSupport(IndexSearcher searcher, List<String> words, Analyzer analyzer) throws Exception {
        MultiFieldQueryParser parser = new MultiFieldQueryParser(new String[]{"title_exact", "content_exact", "desc_exact"}, analyzer);
        return searcher.count(parser.parse("\"" + QueryParser.escape(String.join(" ", words)) + "\""));
    }
    static Sequence best(IndexReader reader, List<List<Choice>> options) throws Exception {
        List<Sequence> beam = List.of(new Sequence(List.of(), 0));
        for (List<Choice> choices : options) {
            List<Sequence> next = new ArrayList<>();
            for (Sequence prefix : beam) for (Choice choice : choices) {
                double score = prefix.score + .15 * Math.log1p(choice.frequency) - choice.cost;
                if (!prefix.words.isEmpty()) score += 2 * Math.log1p(frequency(reader, prefix.words.get(prefix.words.size()-1) + " " + choice.text));
                List<String> words = new ArrayList<>(prefix.words); words.add(choice.text);
                next.add(new Sequence(words, score));
            }
            next.sort(Comparator.<Sequence>comparingDouble(s -> -s.score).thenComparing(s -> String.join(" ", s.words)));
            beam = next.subList(0, Math.min(12, next.size()));
        }
        return beam.get(0);
    }
    static List<Choice> sameFold(String token, Lexicon lexicon, boolean preserveAccents) {
        List<Choice> result = new ArrayList<>();
        boolean accented = !fold(token).equals(token);
        List<Word> variants = lexicon.variants.getOrDefault(fold(token), List.of());
        for (Word word : variants) {
            if (preserveAccents && accented && !word.text.equals(token)) continue;
            result.add(new Choice(word.text, accented && !word.text.equals(token) ? .5 : 0, word.frequency));
        }
        if (result.stream().noneMatch(c -> c.text.equals(token))) result.add(new Choice(token, 0, 0));
        return result;
    }
    /** A spelling correction, else for a query typed without accents its accented form; or null. */
    static String suggest(IndexSearcher searcher, String text, Analyzer analyzer, String host, String type) throws Exception {
        String corrected = correct(searcher, text, analyzer, host, type);
        return corrected != null ? corrected : restoreAccents(searcher, text, analyzer, host, type);
    }

    static Lexicon lexicon(IndexReader reader) throws Exception {
        synchronized (CACHE) {
            Lexicon lexicon = CACHE.get(reader);
            if (lexicon == null) { lexicon = new Lexicon(reader); CACHE.put(reader, lexicon); }
            return lexicon;
        }
    }

    /**
     * "hoc sinh" -> "học sinh". Each word takes the accented forms that occur in
     * the collection; the sequence with the strongest unigram/bigram evidence wins.
     * Shown only with clear evidence: every adjacent pair occurs in at least
     * MIN_ACCENT_PAIR documents, or a single word whose most frequent form is far
     * more frequent than the others. Ambiguous queries get no suggestion.
     */
    static final int MIN_ACCENT_PAIR = 3;
    static String restoreAccents(IndexSearcher searcher, String text, Analyzer analyzer, String host, String type) throws Exception {
        if (text.indexOf('"') >= 0 || text.indexOf('“') >= 0 || text.indexOf('”') >= 0) return null;
        List<String> input = tokens(text, analyzer);
        if (input.isEmpty() || input.size() > 6) return null;
        for (String token : input)
            if (!fold(token).equals(token) || !token.codePoints().allMatch(Character::isLetter)) return null;
        IndexReader reader = searcher.getIndexReader();
        Lexicon lexicon = lexicon(reader);
        List<List<Choice>> options = new ArrayList<>();
        for (String token : input) {
            List<Choice> choices = new ArrayList<>();
            for (Word word : lexicon.variants.getOrDefault(token, List.of())) choices.add(new Choice(word.text, 0, word.frequency));
            if (choices.isEmpty()) return null;
            options.add(choices);
        }
        Sequence best = best(reader, options);
        String candidate = String.join(" ", best.words);
        if (candidate.equals(String.join(" ", input))) return null;
        if (input.size() == 1) {
            List<Word> variants = lexicon.variants.get(input.get(0));
            int top = variants.get(0).frequency, second = variants.size() > 1 ? variants.get(1).frequency : 0;
            if (top < 5 || top < 3 * second) return null;
        } else {
            for (int i = 1; i < best.words.size(); i++)
                if (frequency(reader, best.words.get(i-1) + " " + best.words.get(i)) < MIN_ACCENT_PAIR) return null;
        }
        return matchesFilters(searcher, candidate, analyzer, host, type) ? candidate : null;
    }

    static boolean matchesFilters(IndexSearcher searcher, String candidate, Analyzer analyzer, String host, String type) throws Exception {
        BooleanQuery.Builder filtered = new BooleanQuery.Builder().add(HustSearch.query(candidate, analyzer, false, "phrase"), BooleanClause.Occur.MUST);
        if (!host.isEmpty()) filtered.add(new TermQuery(new Term("domain", host)), BooleanClause.Occur.FILTER);
        if (type.equals("other")) {
            filtered.add(new TermQuery(new Term("file_type", "html")), BooleanClause.Occur.MUST_NOT);
            filtered.add(new TermQuery(new Term("file_type", "pdf")), BooleanClause.Occur.MUST_NOT);
        } else if (!type.equals("all")) filtered.add(new TermQuery(new Term("file_type", type)), BooleanClause.Occur.FILTER);
        return searcher.count(filtered.build()) > 0;
    }

    static String correct(IndexSearcher searcher, String text, Analyzer analyzer, String host, String type) throws Exception {
        if (text.indexOf('"') >= 0 || text.indexOf('“') >= 0 || text.indexOf('”') >= 0) return null;
        List<String> input = tokens(text, analyzer);
        if (input.isEmpty() || input.size() > 12) return null;
        IndexReader reader = searcher.getIndexReader();
        Lexicon lexicon = lexicon(reader);
        if (lexicon.variants.isEmpty()) return null; // An older index needs rebuilding.
        List<List<Choice>> baseline = new ArrayList<>(), expanded = new ArrayList<>();
        for (String token : input) {
            baseline.add(sameFold(token, lexicon, true));
            List<Choice> choices = new ArrayList<>(sameFold(token, lexicon, false));
            String folded = fold(token);
            Map<String,Float> nearby = new HashMap<>();
            if (folded.length() >= 3 && folded.length() <= 40 && folded.codePoints().allMatch(Character::isLetter)) {
                for (String field : List.of("title", "content", "desc")) {
                    Terms terms = MultiTerms.getTerms(reader, field);
                    if (terms == null) continue;
                    FuzzyTermsEnum iterator = new FuzzyTermsEnum(terms, new Term(field, folded), folded.length() < 6 ? 1 : 2, 0, true);
                    var boost = iterator.attributes().addAttribute(BoostAttribute.class);
                    BytesRef term; int seen = 0;
                    while ((term = iterator.next()) != null && seen++ < 200) {
                        String candidate = term.utf8ToString();
                        if (!candidate.equals(folded)) nearby.merge(candidate, boost.getBoost(), Math::max);
                    }
                }
            }
            List<Choice> alternatives = new ArrayList<>();
            for (var entry : nearby.entrySet()) {
                for (Word word : lexicon.variants.getOrDefault(entry.getKey(), List.of()))
                    alternatives.add(new Choice(word.text, 2 + (1 - entry.getValue()) * 2, word.frequency));
            }
            alternatives.sort(Comparator.<Choice>comparingDouble(c -> c.cost - .15 * Math.log1p(c.frequency)).thenComparing(c -> c.text));
            choices.addAll(alternatives.subList(0, Math.min(8, alternatives.size())));
            expanded.add(choices);
        }
        Sequence original = best(reader, baseline), corrected = best(reader, expanded);
        if (input.size() == 1 && !lexicon.variants.containsKey(fold(input.get(0)))) {
            List<Choice> standalone = new ArrayList<>();
            for (Choice choice : expanded.get(0))
                if (choice.frequency >= 3 && choice.cost > 0 && choice.cost <= 3) standalone.add(choice);
            standalone.sort(Comparator.<Choice>comparingDouble(c -> c.cost).thenComparingInt(c -> -c.frequency).thenComparing(c -> c.text));
            if (!standalone.isEmpty()) corrected = new Sequence(List.of(standalone.get(0).text), original.score + MIN_SCORE_GAIN + .01);
        }
        String candidate = String.join(" ", corrected.words), normalized = String.join(" ", input);
        if (candidate.equals(normalized) || corrected.score - original.score < MIN_SCORE_GAIN) return null;
        if (fold(candidate).equals(fold(normalized)) && fold(normalized).equals(normalized)) return null;
        int originalSupport = phraseSupport(searcher, original.words, analyzer);
        if (originalSupport >= 5 || (originalSupport > 0 && phraseSupport(searcher, corrected.words, analyzer) < originalSupport * 3)) return null;
        // A correction must have real phrase evidence, not just frequent standalone words.
        boolean evidence = input.size() == 1;
        for (int i = 1; i < corrected.words.size(); i++)
            if ((!fold(input.get(i)).equals(fold(corrected.words.get(i))) ||
                 !fold(input.get(i-1)).equals(fold(corrected.words.get(i-1))) ||
                 !input.get(i-1).equals(corrected.words.get(i-1)) ||
                 !input.get(i).equals(corrected.words.get(i))) &&
                frequency(reader, corrected.words.get(i-1) + " " + corrected.words.get(i)) >= 1) evidence = true;
        if (!evidence) return null;
        return matchesFilters(searcher, candidate, analyzer, host, type) ? candidate : null;
    }
}
