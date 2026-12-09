import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.regex.Pattern;

/**
 * Index-time duplicate handling (first pass over the input, before any document is written).
 *
 * (a) URL variants: one record per canonical URL key. The key ignores http/https, "www.",
 *     a trailing "/", index.php/index.html, default ports, tracking/session parameters and the
 *     order of query parameters. The kept record has content (if any variant does), then HTTPS,
 *     then the longest content, then the shortest URL.
 * (b) Near-duplicates: records with the same normalized title whose contents have Jaccard
 *     similarity >= MIN_JACCARD over 3-syllable shingles share one duplicate_key, so search
 *     collapses them like exact copies ("Đã gộp N bản trùng"). Titles shared by more than
 *     MAX_TITLE_GROUP pages are treated as generic and not compared. Jaccard is estimated with a
 *     bottom-k MinHash sketch (the SKETCH smallest shingle hashes; exact for short texts).
 *     SimHash was tried first but is unstable on short pages: two copies of a news item that
 *     differ by 23 characters were 6 bits apart, beyond the usual threshold of 3.
 *     Nothing is deleted: every kept record is still indexed and stored.
 * Thresholds are starting values (CHỜ XÁC NHẬN).
 */
final class Dedup {
    static final int MIN_WORDS = 30, MAX_WORDS = 3000, SKETCH = 128;
    static final double MIN_JACCARD = 0.9;
    // Generic titles ("Trường Cơ khí" on 139 staff pages, "export") name different pages built
    // from one template; such title groups are skipped.
    static final int MAX_TITLE_GROUP = 5;
    static final Pattern NON_WORD = Pattern.compile("[^\\p{L}\\p{N}]+");
    static final Set<String> DROP_PARAMS = Set.of("fbclid", "gclid", "sessionid", "phpsessid", "sid", "jsessionid");

    private static final class Candidate {
        final String url; final long rank;
        Candidate(String url, long rank) { this.url = url; this.rank = rank; }
    }
    private static final class Info {
        final String exactKey, titleKey; final long[] sketch;
        Info(String exactKey, String titleKey, long[] sketch) {
            this.exactKey = exactKey; this.titleKey = titleKey; this.sketch = sketch;
        }
    }
    private final Map<String,Candidate> best = new HashMap<>();
    private final Map<String,Info> info = new HashMap<>();
    private final Map<String,String> parent = new HashMap<>();
    private Set<String> kept;
    int urlVariants, nearDuplicatePairs, nearDuplicateGroups;

    static String urlKey(URI uri) {
        String host = uri.getHost().toLowerCase(Locale.ROOT);
        if (host.startsWith("www.")) host = host.substring(4);
        String path = uri.getRawPath() == null || uri.getRawPath().isEmpty() ? "/" : uri.getRawPath();
        path = path.replaceAll("/{2,}", "/").replaceAll("(?i)/(index|default)\\.(php|html?|aspx?)$", "/");
        if (path.length() > 1 && path.endsWith("/")) path = path.substring(0, path.length() - 1);
        List<String> params = new ArrayList<>();
        if (uri.getRawQuery() != null) for (String p : uri.getRawQuery().split("&")) {
            String name = p.split("=", 2)[0].toLowerCase(Locale.ROOT);
            if (p.isEmpty() || name.startsWith("utm_") || DROP_PARAMS.contains(name)) continue;
            params.add(p);
        }
        Collections.sort(params);
        int port = uri.getPort();
        String portPart = port == -1 || port == 80 || port == 443 ? "" : ":" + port;
        return host + portPart + path + (params.isEmpty() ? "" : "?" + String.join("&", params));
    }

    static long rank(URI uri, String url, String content) {
        long r = content.isEmpty() ? 0 : 1L << 62;
        if ("https".equalsIgnoreCase(uri.getScheme())) r += 1L << 60;
        r += Math.min(content.length(), 1L << 40) << 10;
        return r + (1023 - Math.min(url.length(), 1023));
    }

    static String titleKey(String title) {
        return NON_WORD.matcher(HustSearch.nfc(title).toLowerCase(Locale.ROOT)).replaceAll(" ").strip();
    }

    static long mix(long z) { // splitmix64 finalizer
        z = (z ^ (z >>> 30)) * 0xbf58476d1ce4e5b9L;
        z = (z ^ (z >>> 27)) * 0x94d049bb133111ebL;
        return z ^ (z >>> 31);
    }

    static long hash64(String s) {
        long h = 0xcbf29ce484222325L;
        for (byte b : s.getBytes(StandardCharsets.UTF_8)) { h ^= (b & 0xff); h *= 0x100000001b3L; }
        return mix(h);
    }

    /** Bottom-k MinHash sketch of 3-syllable shingles; null when the text is too short to compare. */
    static long[] sketch(String content) {
        String[] words = NON_WORD.matcher(HustSearch.nfc(content).toLowerCase(Locale.ROOT)).replaceAll(" ").strip().split(" ");
        int n = Math.min(words.length, MAX_WORDS);
        if (words[0].isEmpty() || n < MIN_WORDS) return null;
        TreeSet<Long> smallest = new TreeSet<>();
        for (int i = 0; i + 2 < n; i++) {
            smallest.add(hash64(words[i] + ' ' + words[i + 1] + ' ' + words[i + 2]));
            if (smallest.size() > SKETCH) smallest.pollLast();
        }
        return smallest.stream().mapToLong(Long::longValue).toArray();
    }

    /** Jaccard estimate: share of the k smallest hashes of the union that both sketches contain. */
    static double jaccard(long[] x, long[] y) {
        int i = 0, j = 0, seen = 0, both = 0, k = Math.min(SKETCH, Math.max(x.length, y.length));
        while (seen < k && (i < x.length || j < y.length)) {
            if (j >= y.length || (i < x.length && x[i] < y[j])) i++;
            else if (i >= x.length || y[j] < x[i]) j++;
            else { both++; i++; j++; }
            seen++;
        }
        return seen == 0 ? 0 : (double) both / seen;
    }

    /** First pass: called for every valid record. */
    void observe(URI uri, String url, String title, String content) throws Exception {
        String key = urlKey(uri);
        long r = rank(uri, url, content);
        Candidate old = best.get(key);
        if (old == null || r > old.rank) best.put(key, new Candidate(url, r));
        if (!content.isEmpty() && !info.containsKey(url)) {
            info.put(url, new Info(HustSearch.duplicateKey(content), titleKey(title), sketch(content)));
        }
    }

    /** After the first pass: choose kept URLs and cluster near-duplicates among them. */
    void finish() {
        kept = new HashSet<>();
        for (Candidate c : best.values()) kept.add(c.url);
        Map<String,List<Info>> byTitle = new HashMap<>();
        for (Map.Entry<String,Info> e : info.entrySet()) {
            Info i = e.getValue();
            if (kept.contains(e.getKey()) && i.sketch != null && !i.titleKey.isEmpty())
                byTitle.computeIfAbsent(i.titleKey, k -> new ArrayList<>()).add(i);
        }
        Set<String> merged = new HashSet<>();
        for (List<Info> group : byTitle.values()) {
            if (group.size() > MAX_TITLE_GROUP) continue;
            for (int a = 0; a < group.size(); a++) for (int b = a + 1; b < group.size(); b++) {
                Info x = group.get(a), y = group.get(b);
                if (x.exactKey.equals(y.exactKey)) continue; // exact copies are grouped already
                if (jaccard(x.sketch, y.sketch) >= MIN_JACCARD) {
                    nearDuplicatePairs++;
                    union(x.exactKey, y.exactKey);
                    merged.add(x.exactKey); merged.add(y.exactKey);
                }
            }
        }
        Set<String> roots = new HashSet<>();
        for (String k : merged) roots.add(find(k));
        nearDuplicateGroups = roots.size();
    }

    /** Second pass: whether this record is the kept variant of its canonical URL. */
    boolean keep(String url) { return kept.contains(url); }

    /** Duplicate key shared by exact copies and near-duplicates. */
    String groupKey(String exactKey) { return parent.containsKey(exactKey) ? find(exactKey) : exactKey; }

    private String find(String k) {
        String p = parent.getOrDefault(k, k);
        if (p.equals(k)) return k;
        String root = find(p); parent.put(k, root); return root;
    }
    private void union(String a, String b) {
        parent.putIfAbsent(a, a); parent.putIfAbsent(b, b);
        String ra = find(a), rb = find(b);
        if (!ra.equals(rb)) { if (ra.compareTo(rb) < 0) parent.put(rb, ra); else parent.put(ra, rb); }
    }
}
