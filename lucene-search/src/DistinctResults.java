import java.io.IOException;
import java.util.*;
import org.apache.lucene.index.*;
import org.apache.lucene.search.*;

/** Collapse matching copies before counting, paging or exporting results. */
final class DistinctResults {
    static final class Group {
        final String key;
        int doc, copies;
        float score;
        long quality;
        Group(String key, int doc, float score, long quality) {
            this.key = key; this.doc = doc; this.score = score; this.quality = quality; this.copies = 1;
        }
    }
    final List<Group> groups;
    final int matchedDocuments;
    DistinctResults(List<Group> groups, int matchedDocuments) {
        this.groups = groups; this.matchedDocuments = matchedDocuments;
    }

    static DistinctResults collect(IndexSearcher searcher, Query query) throws IOException {
        Map<String,Group> groups = new HashMap<>();
        int[] matches = {0};
        searcher.search(query, new SimpleCollector() {
            SortedDocValues keys;
            NumericDocValues qualities;
            Scorable scorer;
            int base;
            protected void doSetNextReader(LeafReaderContext context) throws IOException {
                base = context.docBase;
                keys = context.reader().getSortedDocValues("duplicate_key");
                qualities = context.reader().getNumericDocValues("source_quality");
            }
            public void setScorer(Scorable scorer) { this.scorer = scorer; }
            public ScoreMode scoreMode() { return ScoreMode.COMPLETE; }
            public void collect(int doc) throws IOException {
                matches[0]++;
                int global = base + doc;
                // Older indexes still work, but need rebuilding to acquire grouping keys.
                String key = keys != null && keys.advanceExact(doc)
                    ? keys.lookupOrd(keys.ordValue()).utf8ToString() : "legacy:" + global;
                long quality = qualities != null && qualities.advanceExact(doc) ? qualities.longValue() : 0;
                float score = scorer.score();
                Group existing = groups.get(key);
                if (existing == null) groups.put(key, new Group(key, global, score, quality));
                else {
                    existing.copies++;
                    int comparison = Float.compare(score, existing.score);
                    if (comparison > 0 || (comparison == 0 && (quality > existing.quality ||
                            (quality == existing.quality && global < existing.doc)))) {
                        existing.doc = global; existing.score = score; existing.quality = quality;
                    }
                }
            }
        });
        List<Group> ordered = new ArrayList<>(groups.values());
        ordered.sort(Comparator.<Group>comparingDouble(g -> -g.score)
            .thenComparingLong(g -> -g.quality).thenComparingInt(g -> g.doc));
        return new DistinctResults(ordered, matches[0]);
    }
}
