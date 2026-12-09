import java.io.IOException;
import java.text.Normalizer;
import java.util.*;
import java.util.regex.*;
import org.apache.lucene.analysis.Analyzer;
import org.apache.lucene.document.Document;
import org.apache.lucene.index.*;
import org.apache.lucene.search.*;
import org.apache.lucene.search.spell.*;
import org.apache.lucene.util.Bits;

/**
 * "Có phải bạn muốn tìm…": spelling suggestions from the index vocabulary.
 *
 * 1. A query syllable that is rare in the collection (document frequency below RARE_DF in
 *    title/desc/content) is replaced by a close, more frequent term found by Lucene's
 *    DirectSpellChecker (Damerau-Levenshtein, at most MAX_EDITS edits, same first letter).
 *    Among the candidates, the one giving the most hits together with the other words wins.
 * 2. Terms are indexed without accents, so accents of the suggestion are restored from the
 *    most frequent accented spelling of that syllable in stored titles, descriptions and the
 *    first CONTENT_CHARS characters of each document (built once per index version).
 *    A wrongly accented but known syllable ("hộc" for "học") is also corrected this way.
 * 3. Real-word errors: if the words (or a quoted phrase) rarely occur in sequence (fewer than
 *    CONTEXT_MAX_CURRENT documents), one syllable is replaced by a neighbour at edit distance 1
 *    that makes the sequence occur in at least CONTEXT_MIN_HITS documents and CONTEXT_RATIO times
 *    more often ("trí tuệ nhân tạp" -> "trí tuệ nhân tạo", "sinh ven" -> "sinh viên").
 * Thresholds are starting values, not yet tuned on real queries (CHỜ XÁC NHẬN).
 */
final class SpellSuggester {
    static final int RARE_DF = 3, MAX_EDITS = 2, CANDIDATES = 5, ACCENT_MIN_COUNT = 3,
        CONTENT_CHARS = 5000, CONTEXT_MIN_HITS = 3, CONTEXT_CANDIDATES = 25,
        CONTEXT_RATIO = 20, CONTEXT_MAX_CURRENT = 50;
    static final Pattern WORD = Pattern.compile("[\\p{L}\\p{M}\\p{N}]+");
    static final Locale VI = Locale.forLanguageTag("vi");
    final DirectSpellChecker checker = new DirectSpellChecker(), nearChecker = new DirectSpellChecker();
    private IndexReader cachedReader;
    private Map<String, Map<String,Integer>> spellings = Map.of();

    SpellSuggester() {
        checker.setMaxEdits(MAX_EDITS);
        checker.setMinPrefix(1);
        checker.setMinQueryLength(2); // Vietnamese syllables are short.
        nearChecker.setMaxEdits(1);
        nearChecker.setMaxQueryFrequency(Integer.MAX_VALUE); // also check very common syllables
        nearChecker.setMinPrefix(1);
        nearChecker.setMinQueryLength(2);
    }

    static final class Result {
        final String text; final boolean typo;
        Result(String text, boolean typo) { this.text = text; this.typo = typo; }
    }

    static String fold(String s) {
        String lower = HustSearch.nfc(s).toLowerCase(VI).replace('đ', 'd');
        return Normalizer.normalize(lower, Normalizer.Form.NFD).replaceAll("\\p{M}+", "");
    }

    /** Folded syllable -> accented spellings with counts, from stored titles and descriptions. */
    synchronized Map<String, Map<String,Integer>> spellings(IndexReader reader) throws IOException {
        if (reader == cachedReader) return spellings;
        Map<String, Map<String,Integer>> map = new HashMap<>();
        StoredFields stored = reader.storedFields();
        Bits live = MultiBits.getLiveDocs(reader);
        Set<String> fields = Set.of("title", "anchor", "content");
        for (int i = 0; i < reader.maxDoc(); i++) {
            if (live != null && !live.get(i)) continue;
            Document d = stored.document(i, fields);
            String text = Optional.ofNullable(d.get("title")).orElse("") + " "
                + head(d.get("anchor"), 2000) + " " + head(d.get("content"), CONTENT_CHARS);
            Matcher m = WORD.matcher(HustSearch.nfc(text));
            while (m.find()) {
                String w = m.group().toLowerCase(VI);
                map.computeIfAbsent(fold(w), k -> new HashMap<>()).merge(w, 1, Integer::sum);
            }
        }
        cachedReader = reader; spellings = map;
        return map;
    }

    static String head(String s, int n) { return s == null ? "" : s.substring(0, Math.min(s.length(), n)); }

    static String best(Map<String,Integer> forms, int min) {
        if (forms == null) return null;
        return forms.entrySet().stream().filter(e -> e.getValue() >= min)
            .max(Comparator.comparing((Map.Entry<String,Integer> e) -> e.getValue())
                .thenComparing(Map.Entry::getKey, Comparator.reverseOrder()))
            .map(Map.Entry::getKey).orElse(null);
    }

    static String matchCase(String original, String word) {
        if (original.length() > 1 && original.equals(original.toUpperCase(VI))) return word.toUpperCase(VI);
        if (Character.isUpperCase(original.codePointAt(0)))
            return word.substring(0, 1).toUpperCase(VI) + word.substring(1);
        return word;
    }

    static boolean hasExact(IndexReader reader) throws IOException {
        return MultiTerms.getTerms(reader, "content_exact") != null;
    }

    static int exactFreq(IndexReader reader, String word) throws IOException {
        int df = 0;
        for (String field : HustSearch.EXACT_FIELDS) df = Math.max(df, reader.docFreq(new Term(field, word)));
        return df;
    }

    static int docFreq(IndexReader reader, String term) throws IOException {
        int df = 0;
        for (String field : List.of("title", "anchor", "content")) df = Math.max(df, reader.docFreq(new Term(field, term)));
        return df;
    }

    /** Returns null when every word looks fine. */
    Result suggest(IndexSearcher searcher, Query filter, String text, String mode, Analyzer analyzer) throws Exception {
        IndexReader reader = searcher.getIndexReader();
        Map<String, Map<String,Integer>> forms = spellings(reader);
        String source = HustSearch.nfc(text);
        List<int[]> spans = new ArrayList<>(); List<String> words = new ArrayList<>();
        Matcher m = WORD.matcher(source);
        while (m.find()) { spans.add(new int[]{m.start(), m.end()}); words.add(m.group()); }
        List<String> out = new ArrayList<>(words);
        boolean[] replaced = new boolean[words.size()];
        boolean typo = false, changed = false;
        // Step 1: syllables that (almost) never occur in the collection.
        for (int i = 0; i < words.size(); i++) {
            String original = words.get(i), lower = original.toLowerCase(VI), folded = fold(lower);
            if (!checkable(folded)) continue;
            if (docFreq(reader, folded) >= RARE_DF) {
                // Known syllable typed with wrong accents, e.g. "hộc bổng" -> "học bổng".
                Map<String,Integer> known = forms.get(folded);
                // Schema 5 indexes keep accents: the typed spelling is wrong if no document uses it.
                boolean unused = hasExact(reader) ? exactFreq(reader, lower) == 0 : known != null && !known.containsKey(lower);
                if (!lower.equals(folded) && known != null && unused) {
                    String fix = best(known, ACCENT_MIN_COUNT);
                    if (fix != null) { out.set(i, matchCase(original, fix)); changed = true; }
                }
                continue;
            }
            SuggestWord[] candidates = checker.suggestSimilar(new Term("content", folded), CANDIDATES, reader,
                SuggestMode.SUGGEST_MORE_POPULAR);
            if (candidates.length == 0) continue;
            String chosen = null; long bestHits = -1;
            for (SuggestWord c : candidates) {
                List<String> trial = new ArrayList<>(out); trial.set(i, c.string);
                long hits = count(searcher, filter, rebuild(source, spans, trial), mode, analyzer);
                if (hits > bestHits) { bestHits = hits; chosen = c.string; }
            }
            out.set(i, chosen); replaced[i] = true;
            typo = changed = true;
        }
        // Step 2: real-word errors ("trí tuệ nhân tạp", "sinh viêm"): every syllable exists, but the
        // sequence never occurs. Try one syllable at edit distance 1 that makes the sequence occur.
        for (List<Integer> segment : segments(source, spans)) {
            if (segment.size() < 2 || segment.size() > 8) continue;
            // A rare sequence can still occur through typos in the pages themselves ("sinh vên"
            // folds to "sinh ven"), so compare with the alternative instead of requiring zero.
            long current = phraseCount(searcher, filter, segment, out, -1, null, analyzer);
            if (current >= CONTEXT_MAX_CURRENT) continue;
            int bestIndex = -1; String bestWord = null; long bestHits = 0;
            for (int i : segment) {
                String folded = fold(out.get(i));
                if (!checkable(folded)) continue;
                for (SuggestWord c : nearChecker.suggestSimilar(new Term("content", folded), CONTEXT_CANDIDATES, reader, SuggestMode.SUGGEST_ALWAYS)) {
                    long hits = phraseCount(searcher, filter, segment, out, i, c.string, analyzer);
                    if (hits > bestHits) { bestHits = hits; bestIndex = i; bestWord = c.string; }
                }
            }
            if (bestHits >= CONTEXT_MIN_HITS && bestHits >= CONTEXT_RATIO * Math.max(current, 1)) { out.set(bestIndex, bestWord); replaced[bestIndex] = true; typo = changed = true; }
        }
        if (!changed) return null;
        restoreAccents(searcher, filter, source, spans, words, out, replaced, mode, analyzer);
        return new Result(rebuild(source, spans, out), typo);
    }

    static boolean checkable(String folded) {
        return folded.length() >= 2 && folded.matches("[a-z]+");
    }

    /** Word indexes of each quoted phrase, or of the whole query when it has no quotes. */
    static List<List<Integer>> segments(String source, List<int[]> spans) {
        String q = HustSearch.QUOTES.matcher(source).replaceAll("\"");
        List<List<Integer>> out = new ArrayList<>();
        Matcher m = HustSearch.PHRASE.matcher(q);
        boolean quoted = false;
        while (m.find()) {
            quoted = true; List<Integer> seg = new ArrayList<>();
            for (int i = 0; i < spans.size(); i++) if (spans.get(i)[0] >= m.start(1) && spans.get(i)[1] <= m.end(1)) seg.add(i);
            out.add(seg);
        }
        if (!quoted) { List<Integer> all = new ArrayList<>(); for (int i = 0; i < spans.size(); i++) all.add(i); out.add(all); }
        return out;
    }

    static long phraseCount(IndexSearcher searcher, Query filter, List<Integer> segment, List<String> out,
                            int index, String word, Analyzer analyzer) throws Exception {
        StringBuilder phrase = new StringBuilder("\"");
        for (int i : segment) phrase.append(i == index ? word : out.get(i)).append(' ');
        return count(searcher, filter, phrase.toString().strip() + "\"", "all", analyzer);
    }

    /**
     * Unaccented syllables of a suggestion get the accented spelling used in the best matching
     * documents at the same place (same neighbouring syllable), else the most frequent spelling.
     */
    void restoreAccents(IndexSearcher searcher, Query filter, String source, List<int[]> spans, List<String> words,
                        List<String> out, boolean[] replaced, String mode, Analyzer analyzer) throws Exception {
        List<String> folded = new ArrayList<>();
        for (String w : out) folded.add(fold(w));
        List<Integer> needed = new ArrayList<>();
        for (int i = 0; i < out.size(); i++)
            if (checkable(folded.get(i)) && out.get(i).toLowerCase(VI).equals(folded.get(i))) needed.add(i);
        if (needed.isEmpty()) return;
        Query q = HustSearch.query(rebuild(source, spans, out), analyzer, false, mode, false);
        if (filter != null) q = new BooleanQuery.Builder().add(q, BooleanClause.Occur.MUST).add(filter, BooleanClause.Occur.FILTER).build();
        List<Map<String,Integer>> votes = new ArrayList<>();
        for (int i = 0; i < out.size(); i++) votes.add(new HashMap<>());
        for (ScoreDoc hit : searcher.search(q, 5).scoreDocs) {
            Document d = searcher.storedFields().document(hit.doc, Set.of("title", "content", "anchor"));
            String text = Optional.ofNullable(d.get("title")).orElse("") + " . " + head(d.get("anchor"), 2000)
                + " . " + head(d.get("content"), 20000);
            List<String> surface = new ArrayList<>(), docFold = new ArrayList<>();
            Matcher m = WORD.matcher(HustSearch.nfc(text));
            while (m.find()) { String w = m.group().toLowerCase(VI); surface.add(w); docFold.add(fold(w)); }
            for (int i : needed) for (int j = 0; j < docFold.size(); j++) {
                if (!docFold.get(j).equals(folded.get(i))) continue;
                boolean left = i > 0 && j > 0 && docFold.get(j - 1).equals(folded.get(i - 1));
                boolean right = i + 1 < out.size() && j + 1 < docFold.size() && docFold.get(j + 1).equals(folded.get(i + 1));
                votes.get(i).merge(surface.get(j), left || right ? 10 : 1, Integer::sum);
            }
        }
        Map<String, Map<String,Integer>> forms = spellings(searcher.getIndexReader());
        for (int i : needed) {
            String fix = best(votes.get(i), 1);
            if (fix == null) fix = best(forms.get(folded.get(i)), 1);
            if (fix != null) out.set(i, matchCase(words.get(i), fix));
        }
    }

    static String rebuild(String source, List<int[]> spans, List<String> words) {
        StringBuilder sb = new StringBuilder(); int last = 0;
        for (int i = 0; i < spans.size(); i++) {
            sb.append(source, last, spans.get(i)[0]).append(words.get(i)); last = spans.get(i)[1];
        }
        return sb.append(source.substring(last)).toString();
    }

    static long count(IndexSearcher searcher, Query filter, String text, String mode, Analyzer analyzer) throws Exception {
        BooleanQuery.Builder q = new BooleanQuery.Builder()
            .add(HustSearch.query(text, analyzer, false, mode, false), BooleanClause.Occur.MUST);
        if (filter != null) q.add(filter, BooleanClause.Occur.FILTER);
        return searcher.count(q.build());
    }
}
