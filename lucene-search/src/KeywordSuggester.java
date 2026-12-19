import java.io.IOException;
import java.text.Normalizer;
import java.util.*;
import java.util.regex.*;
import org.apache.lucene.document.Document;
import org.apache.lucene.index.*;
import org.apache.lucene.util.Bits;

/**
 * Keyword suggestions while typing ("gợi ý từ khóa", /api/suggest).
 *
 * Phrases are taken from the collection once per index version: titles (up to MAX_TITLE
 * characters), short desc parts (link text describing a page) and 2-4 syllable sequences of
 * titles found in at least MIN_NGRAM_DOCS documents. Weight = number of documents. Matching is
 * on the accent-free form, at the start of the phrase first, then at the start of a later
 * word: "ky tuc" -> "ký túc xá", "cntt" -> "clc - cntt". Shown in the most frequent spelling.
 */
final class KeywordSuggester {
    static final int MAX_TITLE = 80, MAX_DESC = 60, MIN_NGRAM_DOCS = 3, MIN_DESC_DOCS = 2, MAX_WORDS = 12;
    static final Pattern WORD = Pattern.compile("[\\p{L}\\p{M}\\p{N}]+");
    static final Locale VI = Locale.forLanguageTag("vi");
    /** Sequences do not start or end with these (folded) words. */
    static final Set<String> EDGE = Set.of("va", "cua", "cac", "cho", "la", "voi", "nhung", "mot", "tai", "den",
        "tu", "khi", "de", "ve", "theo", "nhu", "cung", "da", "se", "thi", "ma", "trong", "tren", "the", "and",
        "of", "to", "in", "for", "on", "with", "a", "an", "at", "by", "nay", "do", "co", "duoc", "hoac");

    static final class Entry {
        final String text, key; final int weight;
        Entry(String text, String key, int weight) { this.text = text; this.key = key; this.weight = weight; }
    }

    static final double CUT_OFF = .9;
    private IndexReader cachedReader;
    private Synonyms cachedSynonyms;
    private List<Entry> entries = List.of();

    /** Lower case without accents, one character for one character (offsets stay valid). */
    static String fold(String s) {
        StringBuilder out = new StringBuilder(s.length());
        for (int i = 0; i < s.length(); i++) {
            char c = Character.toLowerCase(s.charAt(i));
            if (c == 'đ') { out.append('d'); continue; }
            if (c < 128 || Character.isSurrogate(c)) { out.append(c); continue; }
            String base = Normalizer.normalize(String.valueOf(c), Normalizer.Form.NFD);
            out.append(base.isEmpty() ? c : base.charAt(0));
        }
        return out.toString();
    }

    static String clean(String s) {
        return HustSearch.nfc(s == null ? "" : s).replaceAll("\\s+", " ").strip().toLowerCase(VI);
    }

    /** Word sequences of 2..5 words; 5-word ones are only used to find cut-off shorter ones. */
    static void sequences(List<String> words, Map<String,String> found, Set<String> sequenceKeys) {
        for (int n = 2; n <= 5; n++) for (int s = 0; s + n <= words.size(); s++) {
            String first = fold(words.get(s)), last = fold(words.get(s + n - 1));
            if (EDGE.contains(first) || EDGE.contains(last) || first.chars().allMatch(Character::isDigit)) continue;
            String phrase = String.join(" ", words.subList(s, s + n));
            String key = fold(phrase);
            found.putIfAbsent(key, phrase); sequenceKeys.add(key);
        }
    }

    static List<String> words(String text) {
        List<String> out = new ArrayList<>();
        Matcher m = WORD.matcher(text);
        while (m.find()) out.add(m.group());
        return out;
    }

    synchronized List<Entry> entries(IndexReader reader, Synonyms synonyms) throws IOException {
        if (reader == cachedReader && synonyms == cachedSynonyms) return entries;
        Set<String> sequenceKeys = new HashSet<>();
        Map<String, Map<String,Integer>> forms = new HashMap<>();
        Map<String,Integer> docs = new HashMap<>();
        Set<String> titles = new HashSet<>(), descs = new HashSet<>();
        StoredFields stored = reader.storedFields();
        Bits live = MultiBits.getLiveDocs(reader);
        for (int i = 0; i < reader.maxDoc(); i++) {
            if (live != null && !live.get(i)) continue;
            Document d = stored.document(i, Set.of("title", "anchor"));
            Map<String,String> found = new HashMap<>();
            String title = clean(d.get("title"));
            List<String> words = words(title);
            if (title.length() >= 3 && title.length() <= MAX_TITLE && words.size() <= MAX_WORDS && !words.isEmpty()) {
                String key = fold(title); found.put(key, title); titles.add(key);
            }
            for (String part : Optional.ofNullable(d.get("anchor")).orElse("").split(" \\| ")) {
                String desc = clean(part);
                if (desc.length() >= 3 && desc.length() <= MAX_DESC && WORD.matcher(desc).find()) {
                    String key = fold(desc); found.putIfAbsent(key, desc); descs.add(key);
                }
                if (desc.length() <= 300) sequences(words(desc), found, sequenceKeys);
            }
            sequences(words, found, sequenceKeys);
            for (Map.Entry<String,String> e : found.entrySet()) {
                docs.merge(e.getKey(), 1, Integer::sum);
                forms.computeIfAbsent(e.getKey(), k -> new HashMap<>()).merge(e.getValue(), 1, Integer::sum);
            }
        }
        // A sequence nearly always followed (or preceded) by the same word is a cut-off piece:
        // "học bách" -> "đại học bách khoa", "bách khoa hà" -> "bách khoa hà nội".
        Map<String,Integer> right = new HashMap<>(), left = new HashMap<>();
        for (String key : sequenceKeys) {
            int n = docs.get(key), space = key.indexOf(' ');
            if (space < 0) continue;
            right.merge(key.substring(0, key.lastIndexOf(' ')), n, Math::max);
            left.merge(key.substring(space + 1), n, Math::max);
        }
        // Synonym terms ("ký túc xá", "CNTT") are suggestions too.
        Map<String,Integer> synonymTerms = new HashMap<>();
        if (synonyms != null) for (Map.Entry<String,String> e : synonyms.display.entrySet()) {
            // Abbreviations keep their capitals ("CNTT").
            String text = HustSearch.nfc(e.getValue()).replaceAll("\\s+", " ").strip(), key = fold(text);
            int n = synonyms.docs.getOrDefault(e.getKey(), MIN_NGRAM_DOCS);
            synonymTerms.merge(key, n, Math::max);
            forms.computeIfAbsent(key, k -> new HashMap<>()).merge(text, Integer.MAX_VALUE / 2, Integer::sum);
            docs.merge(key, 0, Integer::sum);
        }
        List<Entry> out = new ArrayList<>();
        for (Map.Entry<String,Integer> e : docs.entrySet()) {
            String key = e.getKey(); int n = Math.max(e.getValue(), synonymTerms.getOrDefault(key, 0));
            boolean sequence = sequenceKeys.contains(key) && !titles.contains(key) && !descs.contains(key) && !synonymTerms.containsKey(key);
            if (sequence && (key.split(" ").length > 4 || right.getOrDefault(key, 0) >= CUT_OFF * n
                || left.getOrDefault(key, 0) >= CUT_OFF * n)) continue;
            boolean keep = titles.contains(key) || (descs.contains(key) && n >= MIN_DESC_DOCS) || n >= MIN_NGRAM_DOCS
                || synonymTerms.containsKey(key);
            if (!keep) continue;
            String text = SpellSuggester.best(forms.get(key), 1);
            if (text != null && text.length() == key.length()) out.add(new Entry(text, key, n));
        }
        // Heaviest first: a scan stops early once enough prefix matches are found.
        out.sort(Comparator.comparingInt((Entry x) -> -x.weight).thenComparing(x -> x.key.length()).thenComparing(x -> x.key));
        cachedReader = reader; cachedSynonyms = synonyms; entries = out;
        return out;
    }

    List<Map<String,Object>> suggest(IndexReader reader, Synonyms synonyms, String prefix, int size) throws IOException {
        String q = fold(clean(prefix));
        if (q.isEmpty() || !WORD.matcher(q).find()) return List.of();
        List<Entry> all = entries(reader, synonyms);
        List<Map<String,Object>> starts = new ArrayList<>(), inside = new ArrayList<>();
        for (Entry e : all) {
            if (starts.size() >= size) break;
            int at = e.key.startsWith(q) ? 0 : -1;
            if (at < 0 && inside.size() < size) {
                int i = e.key.indexOf(" " + q);
                if (i >= 0) at = i + 1;
            }
            if (at < 0 || e.key.equals(q) && e.weight < 2) continue;
            Map<String,Object> item = new LinkedHashMap<>();
            item.put("text", e.text); item.put("documents", e.weight);
            item.put("highlight", List.of(at, at + q.length()));
            (at == 0 ? starts : inside).add(item);
        }
        List<Map<String,Object>> out = new ArrayList<>(starts);
        for (Map<String,Object> item : inside) if (out.size() < size) out.add(item);
        return out.subList(0, Math.min(size, out.size()));
    }
}
