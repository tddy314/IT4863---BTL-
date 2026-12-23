import java.io.IOException;
import java.nio.file.Path;
import java.util.*;
import java.util.regex.Pattern;

import org.apache.lucene.analysis.*;
import org.apache.lucene.analysis.miscellaneous.ASCIIFoldingFilter;
import org.apache.lucene.analysis.standard.StandardTokenizer;
import org.apache.lucene.document.Document;
import org.apache.lucene.index.*;
import org.apache.lucene.search.IndexSearcher;
import org.apache.lucene.search.suggest.InputIterator;
import org.apache.lucene.search.suggest.Lookup;
import org.apache.lucene.search.suggest.analyzing.BlendedInfixSuggester;
import org.apache.lucene.store.ByteBuffersDirectory;
import org.apache.lucene.util.Bits;
import org.apache.lucene.util.BytesRef;

/**
 * Keyword suggestions (autocomplete) while the user types.
 *
 * Candidates come from the collection itself: n-grams of 1-3 VnCoreNLP words
 * (2-6 syllables) inside title segments, so a suggestion never ends half way
 * through a compound word, plus short anchor texts from the introduction field. Each candidate is
 * weighted by the number of distinct documents (content copies counted once)
 * that contain it. Lucene's BlendedInfixSuggester matches the typed words in
 * any position, the last one as a prefix, and prefers matches near the start.
 * Matching is accent-insensitive: "hoc b" completes to "học bổng".
 */
final class KeywordSuggester implements AutoCloseable {
    static final int MIN_DOCUMENTS = 3;
    static final int MAX_CANDIDATES = 200_000;
    static final Pattern SEGMENTS = Pattern.compile("[\\p{Punct}–—…“”‘’|•·]+|\\s{2,}");
    static final Pattern WORD = Pattern.compile("[\\p{L}\\p{N}\\p{M}]+");
    // Function words that make poor first/last words of a suggestion.
    static final Set<String> EDGE_STOP = Set.of(
        "và", "của", "các", "cho", "với", "tại", "trong", "về", "là", "được", "những",
        "đến", "từ", "theo", "có", "một", "để", "khi", "đã", "sẽ", "bị", "do", "này",
        "đó", "ở", "dành", "giữa", "trở", "năm", "ngày", "tháng", "lần", "người", "bạn",
        "giúp", "tới", "nhất", "hơn", "rất", "cùng", "như", "nào", "gì", "sau", "trước",
        "lên", "ra", "vào", "qua", "mới", "viên", "nhiều", "hay", "hoặc", "nhưng", "thì", "the", "of", "and", "for", "in", "on", "to", "a", "an");

    final ByteBuffersDirectory directory = new ByteBuffersDirectory();
    final Analyzer analyzer = folding();
    final BlendedInfixSuggester suggester;
    final int candidates;

    static Analyzer folding() {
        return new Analyzer() {
            protected TokenStreamComponents createComponents(String field) {
                StandardTokenizer tokenizer = new StandardTokenizer();
                return new TokenStreamComponents(tokenizer,
                    new ASCIIFoldingFilter(new LowerCaseFilter(tokenizer)));
            }
        };
    }

    static List<String> words(String text) {
        List<String> out = new ArrayList<>();
        var m = WORD.matcher(HustSearch.nfc(text).toLowerCase(Locale.ROOT));
        while (m.find()) out.add(m.group());
        return out;
    }

    static boolean usable(List<String> words, int from, int to) {
        String first = words.get(from), last = words.get(to - 1);
        if (EDGE_STOP.contains(first) || EDGE_STOP.contains(last)) return false;
        if (!Character.isLetter(first.codePointAt(0))) return false;
        for (int i = from; i < to; i++) if (words.get(i).length() > 40) return false;
        return true;
    }

    /**
     * Title split at punctuation into runs of words. With VnCoreNLP, a word may
     * span several syllables ("học bổng"); otherwise each syllable is a word.
     * Word forms are aligned back to the title's syllables on accent-folded
     * characters, because VnCoreNLP may move tone marks ("hóa" -> "hoá") or split
     * a syllable ("PH2" -> "PH 2"); the title's own spelling is kept. On any
     * mismatch the title falls back to syllables.
     */
    static List<List<String>> runs(String title, VietnameseSegmenter segmenter, Path cache) {
        List<String> syllables = new ArrayList<>();
        List<Boolean> breaks = new ArrayList<>();
        List<List<String>> fallback = new ArrayList<>();
        for (String segment : SEGMENTS.split(title)) {
            List<String> w = words(segment);
            if (w.isEmpty()) continue;
            fallback.add(w);
            for (int i = 0; i < w.size(); i++) { syllables.add(w.get(i)); breaks.add(i == 0); }
        }
        if (segmenter == null || syllables.size() < 2) return fallback;
        String segmented;
        try {
            segmented = cache != null ? HustSearch.segmentedCached(title, cache) : segmenter.segment(title);
        } catch (Exception ex) { return fallback; }
        List<List<String>> out = new ArrayList<>();
        int position = 0, start = 0;
        StringBuilder wordChars = new StringBuilder(), titleChars = new StringBuilder();
        for (String token : segmented.split("\\s+")) {
            List<String> parts = words(token.replace('_', ' '));
            if (parts.isEmpty()) continue;
            wordChars.append(ContextSpelling.fold(String.join("", parts)));
            while (titleChars.length() < wordChars.length() && position < syllables.size())
                titleChars.append(ContextSpelling.fold(syllables.get(position++)));
            if (titleChars.length() > wordChars.length()) continue; // token split a syllable
            if (!titleChars.toString().equals(wordChars.toString())) return fallback;
            boolean newRun = out.isEmpty();
            for (int i = start; i < position; i++) newRun |= breaks.get(i);
            if (newRun) out.add(new ArrayList<>());
            out.get(out.size() - 1).add(String.join(" ", syllables.subList(start, position)));
            start = position; wordChars.setLength(0); titleChars.setLength(0);
        }
        return position == syllables.size() && wordChars.length() == 0 ? out : fallback;
    }

    /** Phrases a document contributes, each at most once. */
    static Set<String> phrases(String title, String introductions, VietnameseSegmenter segmenter, Path cache) {
        Set<String> out = new HashSet<>();
        for (List<String> w : runs(title, segmenter, cache)) {
            for (int n = 1; n <= 3; n++)
                for (int i = 0; i + n <= w.size(); i++) {
                    String phrase = String.join(" ", w.subList(i, i + n));
                    int syllables = phrase.split(" ").length;
                    if (syllables >= 2 && syllables <= 6 && usable(w, i, i + n)) out.add(phrase);
                }
        }
        for (String line : introductions.split("\\R+")) {
            List<String> w = words(line);
            if (w.size() >= 2 && w.size() <= 6 && usable(w, 0, w.size())) out.add(String.join(" ", w));
        }
        return out;
    }

    KeywordSuggester(IndexSearcher searcher, VietnameseSegmenter segmenter, Path cache) throws IOException {
        IndexReader reader = searcher.getIndexReader();
        Map<String,int[]> counts = new HashMap<>();
        Set<String> seenContent = new HashSet<>();
        Set<String> fields = Set.of("title", "desc_display", "duplicate_key");
        StoredFields stored = reader.storedFields();
        Bits live = MultiBits.getLiveDocs(reader);
        for (int doc = 0; doc < reader.maxDoc(); doc++) {
            if (live != null && !live.get(doc)) continue;
            Document d = stored.document(doc, fields);
            String key = d.get("duplicate_key");
            if (key != null && !seenContent.add(key)) continue;
            String title = Objects.toString(d.get("title"), "");
            String desc = Objects.toString(d.get("desc_display"), "");
            for (String phrase : phrases(title, desc, segmenter, cache)) counts.computeIfAbsent(phrase, k -> new int[1])[0]++;
        }
        List<Map.Entry<String,int[]>> kept = new ArrayList<>();
        for (var e : counts.entrySet()) if (e.getValue()[0] >= MIN_DOCUMENTS) kept.add(e);
        kept.sort((a, b) -> Integer.compare(b.getValue()[0], a.getValue()[0]));
        if (kept.size() > MAX_CANDIDATES) kept = kept.subList(0, MAX_CANDIDATES);
        candidates = kept.size();
        suggester = new BlendedInfixSuggester(directory, analyzer);
        Iterator<Map.Entry<String,int[]>> it = kept.iterator();
        suggester.build(new InputIterator() {
            Map.Entry<String,int[]> current;
            public BytesRef next() {
                if (!it.hasNext()) return null;
                current = it.next();
                return new BytesRef(current.getKey());
            }
            public long weight() { return current.getValue()[0]; }
            public BytesRef payload() { return null; }
            public boolean hasPayloads() { return false; }
            public Set<BytesRef> contexts() { return null; }
            public boolean hasContexts() { return false; }
        });
    }

    List<String> lookup(String text, int size) throws IOException {
        if (candidates == 0) return List.of();
        String key = HustSearch.nfc(text).strip();
        if (words(key).isEmpty()) return List.of();
        String typed = String.join(" ", words(key));
        String folded = ContextSpelling.fold(typed);
        // The accented form of exactly what was typed comes first ("hoc sinh" ->
        // "học sinh"), then phrases starting with the typed words in order, then
        // phrases containing them, then the rest (infix order).
        List<List<String>> tiers = List.of(new ArrayList<>(), new ArrayList<>(), new ArrayList<>(), new ArrayList<>());
        for (Lookup.LookupResult r : suggester.lookup(key, size * 5, true, false)) {
            String value = r.key.toString();
            // Do not repeat exactly what was typed; its accented form is useful.
            if (value.equals(typed)) continue;
            String f = ContextSpelling.fold(value);
            int tier = f.equals(folded) ? 0 : f.startsWith(folded) ? 1 : f.contains(" " + folded) ? 2 : 3;
            if (!tiers.get(tier).contains(value)) tiers.get(tier).add(value);
        }
        List<String> out = new ArrayList<>();
        for (List<String> tier : tiers) for (String value : tier) if (out.size() < size) out.add(value);
        return out;
    }

    public void close() throws IOException { suggester.close(); analyzer.close(); directory.close(); }
}
