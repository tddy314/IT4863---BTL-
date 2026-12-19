import java.io.IOException;
import java.nio.file.*;
import java.util.*;
import com.fasterxml.jackson.databind.JsonNode;
import org.apache.lucene.analysis.Analyzer;

/**
 * Query-time synonym expansion from data/hust/synonyms.json (built by
 * `python -m hust_collect synonyms`): abbreviations defined in the pages ("Ký túc xá (KTX)")
 * and i/y spelling variants ("thạc sĩ" / "thạc sỹ"). Terms are compared after the same
 * analysis as the "content" field (lower case, accents removed), so "ktx", "KTX",
 * "ky tuc xa" and "ký túc xá" all find the group. No re-indexing is needed.
 */
final class Synonyms {
    // Alternatives score lower than what the user typed (CHỜ XÁC NHẬN).
    static final float BOOST = Float.parseFloat(System.getProperty("hust.synonymBoost", "0.6"));

    /** Folded term sequence ("ky tuc xa") -> alternatives as token lists. */
    final Map<String, List<List<String>>> alternatives = new HashMap<>();
    /** Folded term sequence -> written form for display ("ký túc xá"). */
    final Map<String, String> display = new HashMap<>();
    /** Folded term sequence -> number of documents behind its group. */
    final Map<String, Integer> docs = new HashMap<>();
    int longest = 1;
    final int groups;

    Synonyms(JsonNode root, Analyzer analysis) throws IOException {
        int count = 0;
        for (JsonNode group : root.path("groups")) {
            List<List<String>> members = new ArrayList<>();
            List<String> written = new ArrayList<>();
            for (JsonNode term : group.path("terms")) {
                List<String> tokens = HustSearch.terms(analysis, "content", term.asText(""));
                if (tokens.isEmpty() || members.contains(tokens)) continue;
                members.add(tokens); written.add(HustSearch.nfc(term.asText("")).strip());
            }
            if (members.size() < 2) continue;
            count++;
            for (int i = 0; i < members.size(); i++) {
                String key = String.join(" ", members.get(i));
                display.putIfAbsent(key, written.get(i));
                docs.merge(key, group.path("docs").asInt(0), Math::max);
                List<List<String>> alts = alternatives.computeIfAbsent(key, k -> new ArrayList<>());
                for (int j = 0; j < members.size(); j++)
                    if (j != i && !alts.contains(members.get(j))) alts.add(members.get(j));
                longest = Math.max(longest, members.get(i).size());
            }
        }
        groups = count;
    }

    static Synonyms load(Path file, Analyzer analysis) throws IOException {
        if (file == null || !Files.isRegularFile(file)) return null;
        return new Synonyms(HustSearch.JSON.readTree(file.toFile()), analysis);
    }

    static final class Match {
        final int start, end; final List<List<String>> alternatives;
        Match(int start, int end, List<List<String>> alternatives) { this.start = start; this.end = end; this.alternatives = alternatives; }
    }

    /** Left to right, longest sequence first; matches do not overlap. */
    List<Match> find(List<String> tokens) {
        List<Match> out = new ArrayList<>();
        for (int i = 0; i < tokens.size(); ) {
            Match found = null;
            for (int n = Math.min(longest, tokens.size() - i); n >= 1 && found == null; n--) {
                List<List<String>> alts = alternatives.get(String.join(" ", tokens.subList(i, i + n)));
                if (alts != null) found = new Match(i, i + n, alts);
            }
            if (found == null) i++;
            else { out.add(found); i = found.end; }
        }
        return out;
    }

    String written(List<String> tokens) {
        String key = String.join(" ", tokens);
        return display.getOrDefault(key, key);
    }
}
