import java.util.*;
import java.util.regex.Matcher;
import org.apache.lucene.analysis.Analyzer;
import org.apache.lucene.document.Document;
import org.apache.lucene.index.*;
import org.apache.lucene.search.*;

/**
 * Pseudo-relevance feedback (Rocchio): "phản hồi giả lập".
 *
 * The first K distinct results are assumed relevant. Each is turned into a tf-idf vector over
 * title + desc + the first CHARS characters of content (VnCoreNLP words when the index has
 * them, else syllables), normalised to unit length; the centroid of these vectors gives the
 * expansion terms. New query = alpha * original + beta * centroid: the original query stays
 * mandatory (alpha = 1, the same matches), the TERMS best new terms are optional clauses
 * weighted beta * w / max(w). Feedback therefore only reorders results.
 * K, TERMS, BETA and MAX_DF are starting values (CHỜ XÁC NHẬN).
 */
final class Feedback {
    static final int K = 5, TERMS = 10, CHARS = 5000;
    static final float BETA = Float.parseFloat(System.getProperty("hust.prfBeta", "0.5"));
    /** Terms in more than this share of documents carry no topic. */
    static final double MAX_DF = .1;
    static final java.util.regex.Pattern WHITESPACE_TOKEN = java.util.regex.Pattern.compile("\\S+");
    /** Folded function words and site boilerplate never used for expansion. */
    static final Set<String> STOP = Set.of(
        "va", "cua", "cac", "cho", "la", "co", "duoc", "trong", "voi", "nhung", "mot", "nay", "do", "tai",
        "den", "tu", "khi", "de", "ve", "theo", "nhu", "cung", "da", "se", "thi", "ma", "nhieu", "hon",
        "ra", "vao", "len", "neu", "hoac", "tren", "duoi", "sau", "truoc", "nam", "ngay", "thang", "so",
        "nhat", "rat", "deu", "con", "khong", "chua", "dang", "bi", "boi", "nen", "vi", "the", "and", "of",
        "to", "in", "for", "on", "with", "is", "are", "by", "an", "at", "from", "http", "https", "www",
        "com", "vn", "edu", "html", "php", "xem", "them", "tin", "bai", "viet", "trang", "chu", "lien", "he",
        "link", "website", "email", "hoi", "click", "here", "more", "read");

    static final class Expansion {
        final Query query; final List<String> terms;
        Expansion(Query query, List<String> terms) { this.query = query; this.terms = terms; }
    }

    static boolean useful(String term) {
        // Letters only (no e-mail addresses, numbers, codes).
        if (term.length() < 2 || !term.matches("[a-z]+(_[a-z]+)*")) return false;
        for (String part : term.split("_")) if (!STOP.contains(part) && !part.chars().allMatch(Character::isDigit)) return true;
        return false;
    }

    /** Returns null when nothing useful was found. */
    static Expansion expand(IndexSearcher searcher, DistinctResults first, String text, Analyzer analysis) throws Exception {
        if (first.groups.isEmpty()) return null;
        IndexReader reader = searcher.getIndexReader();
        boolean words = HustSearch.segmenter != null && MultiTerms.getTerms(reader, "content_words") != null;
        String field = words ? "content_words" : "content";
        String[] fields = words ? new String[]{"title_words", "anchor_words", "content_words"} : new String[]{"title", "anchor", "content"};
        // Query words (and each of their syllables) are not "new" terms.
        Set<String> typed = new HashSet<>(HustSearch.terms(analysis, "content", text.replace("\"", " ")));
        if (words) for (String t : HustSearch.terms(analysis, field, HustSearch.segmenter.segment(text.replace("\"", " ")))) typed.add(t);
        int n = Math.max(1, reader.numDocs());
        Map<String,Double> centroid = new HashMap<>(), idf = new HashMap<>();
        Map<String, Map<String,Integer>> surfaces = new HashMap<>();
        int used = 0;
        for (DistinctResults.Group hit : first.groups.subList(0, Math.min(K, first.groups.size()))) {
            Document d = searcher.storedFields().document(hit.doc, Set.of("title", "anchor", "content"));
            String body = Optional.ofNullable(d.get("title")).orElse("") + " . "
                + SpellSuggester.head(d.get("anchor"), 2000) + " . " + SpellSuggester.head(d.get("content"), CHARS);
            // Count terms and remember how each is written in these pages (for display).
            String analysed = words ? HustSearch.segmenter.segment(body) : body;
            Map<String,Integer> tf = new HashMap<>();
            Matcher raw = (words ? WHITESPACE_TOKEN : SpellSuggester.WORD).matcher(analysed);
            while (raw.find()) {
                List<String> one = HustSearch.terms(analysis, field, raw.group());
                if (one.size() != 1) continue;
                String t = one.get(0);
                if (!useful(t) || typed.contains(t)) continue;
                tf.merge(t, 1, Integer::sum);
                surfaces.computeIfAbsent(t, k -> new HashMap<>()).merge(raw.group().replace('_', ' ').toLowerCase(SpellSuggester.VI), 1, Integer::sum);
            }
            Map<String,Double> vector = new HashMap<>();
            double norm = 0;
            for (Map.Entry<String,Integer> e : tf.entrySet()) {
                Double w = idf.get(e.getKey());
                if (w == null) {
                    int df = reader.docFreq(new Term(field, e.getKey()));
                    w = df < 2 || df > MAX_DF * n ? 0.0 : Math.log((double) n / df);
                    idf.put(e.getKey(), w);
                }
                if (w == 0) continue;
                double v = (1 + Math.log(e.getValue())) * w;
                vector.put(e.getKey(), v); norm += v * v;
            }
            if (norm == 0) continue;
            used++;
            double length = Math.sqrt(norm);
            for (Map.Entry<String,Double> e : vector.entrySet()) centroid.merge(e.getKey(), e.getValue() / length, Double::sum);
        }
        if (used == 0) return null;
        List<Map.Entry<String,Double>> best = new ArrayList<>(centroid.entrySet());
        best.sort(Map.Entry.<String,Double>comparingByValue().reversed().thenComparing(Map.Entry.comparingByKey()));
        best = best.subList(0, Math.min(TERMS, best.size()));
        if (best.isEmpty()) return null;
        double top = best.get(0).getValue();
        float[] boosts = {HustSearch.TITLE_BOOST, HustSearch.ANCHOR_BOOST, HustSearch.CONTENT_BOOST};
        BooleanQuery.Builder extra = new BooleanQuery.Builder();
        List<String> shown = new ArrayList<>();
        for (Map.Entry<String,Double> e : best) {
            BooleanQuery.Builder term = new BooleanQuery.Builder();
            for (int f = 0; f < fields.length; f++)
                term.add(new BoostQuery(new TermQuery(new Term(fields[f], e.getKey())), boosts[f]), BooleanClause.Occur.SHOULD);
            extra.add(new BoostQuery(term.build(), (float) (BETA * e.getValue() / top)), BooleanClause.Occur.SHOULD);
            String form = SpellSuggester.best(surfaces.get(e.getKey()), 1);
            shown.add(form == null ? e.getKey().replace('_', ' ') : form);
        }
        return new Expansion(extra.build(), shown);
    }

    /** alpha * original (mandatory) + beta * expansion (optional). */
    static Query combine(Query original, Expansion expansion) {
        return new BooleanQuery.Builder().add(original, BooleanClause.Occur.MUST)
            .add(expansion.query, BooleanClause.Occur.SHOULD).build();
    }
}
