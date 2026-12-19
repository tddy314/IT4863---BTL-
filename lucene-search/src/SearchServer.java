import com.sun.net.httpserver.*;
import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.time.Instant;
import java.util.*;
import java.util.concurrent.*;
import java.util.regex.Matcher;
import org.apache.lucene.analysis.Analyzer;
import org.apache.lucene.document.Document;
import org.apache.lucene.index.*;
import org.apache.lucene.search.*;
import org.apache.lucene.search.similarities.BM25Similarity;
import org.apache.lucene.store.*;

/** Same-origin web app and read-only JSON API backed by a shared Lucene searcher. */
final class SearchServer implements AutoCloseable {
    final Directory directory;
    final SearcherManager manager;
    final Analyzer analyzer = HustSearch.analyzer();
    final Path web;
    volatile long refreshed;
    volatile boolean nlpLoaded;
    final SpellSuggester spell = new SpellSuggester();
    final KeywordSuggester keywords = new KeywordSuggester();
    // Auto-correction only when the corrected query finds at least this many results (CHỜ XÁC NHẬN).
    static final int AUTO_MIN_HITS = 3;
    final Path synonymsFile;
    volatile Synonyms synonyms;
    volatile long synonymsModified = Long.MIN_VALUE;

    SearchServer(Path index, Path web) throws Exception { this(index, web, null); }

    SearchServer(Path index, Path web, Path synonymsFile) throws Exception {
        this.web = web.toAbsolutePath().normalize();
        // Default: data/hust/synonyms.json next to data/hust/lucene-index.
        this.synonymsFile = synonymsFile != null ? synonymsFile : index.toAbsolutePath().normalize().resolveSibling("synonyms.json");
        loadSynonyms();
        directory = FSDirectory.open(index);
        if (!DirectoryReader.indexExists(directory)) {
            directory.close();
            throw new IllegalArgumentException("Chưa có chỉ mục. Chạy: python scripts/app.py index");
        }
        manager = new SearcherManager(directory, new SearcherFactory() {
            public IndexSearcher newSearcher(IndexReader reader, IndexReader previous) {
                IndexSearcher searcher = new IndexSearcher(reader);
                searcher.setSimilarity(new BM25Similarity());
                return searcher;
            }
        });
        IndexSearcher searcher = acquire();
        try { ensureNlp(searcher); } finally { manager.release(searcher); }
        // Build the accent table for spelling suggestions without delaying start-up.
        Thread warm = new Thread(() -> {
            try {
                IndexSearcher s = acquire();
                try { spell.spellings(s.getIndexReader()); keywords.entries(s.getIndexReader(), synonyms); } finally { manager.release(s); }
            } catch (Exception ignored) {}
        }, "spell-warmup");
        warm.setDaemon(true); warm.start();
    }

    synchronized void ensureNlp(IndexSearcher searcher) throws Exception {
        boolean needed = report(searcher).path("word_segmentation").asText().startsWith("vncorenlp");
        if (needed && !nlpLoaded) { HustSearch.segmenter = new VietnameseSegmenter(); nlpLoaded = true; }
    }

    IndexSearcher acquire() throws IOException {
        long now = System.nanoTime();
        if (now - refreshed > TimeUnit.SECONDS.toNanos(3)) {
            manager.maybeRefresh(); refreshed = now;
            loadSynonyms();
        }
        return manager.acquire();
    }

    /** (Re)loads synonyms.json when it changed; a broken file keeps the previous dictionary. */
    synchronized void loadSynonyms() {
        try {
            long modified = Files.isRegularFile(synonymsFile) ? Files.getLastModifiedTime(synonymsFile).toMillis() : -1;
            if (modified == synonymsModified) return;
            synonyms = modified < 0 ? null : Synonyms.load(synonymsFile, analyzer);
            synonymsModified = modified;
        } catch (Exception ex) {
            System.err.println("Không đọc được " + synonymsFile + ": " + ex.getMessage());
        }
    }

    static boolean flag(Map<String,String> p, String key, boolean fallback) {
        String v = p.getOrDefault(key, "");
        if (v.isEmpty()) return fallback;
        if (!v.equals("0") && !v.equals("1")) throw new IllegalArgumentException("Giá trị " + key + " không hợp lệ.");
        return v.equals("1");
    }

    /** Damerau-Levenshtein (optimal string alignment) distance. */
    static int distance(String a, String b) {
        int[][] d = new int[a.length() + 1][b.length() + 1];
        for (int i = 0; i <= a.length(); i++) d[i][0] = i;
        for (int j = 0; j <= b.length(); j++) d[0][j] = j;
        for (int i = 1; i <= a.length(); i++) for (int j = 1; j <= b.length(); j++) {
            int cost = a.charAt(i - 1) == b.charAt(j - 1) ? 0 : 1;
            d[i][j] = Math.min(Math.min(d[i - 1][j] + 1, d[i][j - 1] + 1), d[i - 1][j - 1] + cost);
            if (i > 1 && j > 1 && a.charAt(i - 1) == b.charAt(j - 2) && a.charAt(i - 2) == b.charAt(j - 1))
                d[i][j] = Math.min(d[i][j], d[i - 2][j - 2] + 1);
        }
        return d[a.length()][b.length()];
    }

    /**
     * Guard against wrong corrections ("qưerty asdf" -> "query adds"). Accent-only changes are
     * always fine. Otherwise at most half of the words (at least 1) may change, a one-word query
     * only if the word has 4+ letters, and each changed word at most 1 edit when it has 4 letters
     * or fewer, 2 edits when longer (CHỜ XÁC NHẬN).
     */
    static boolean plausibleCorrection(String original, String corrected) {
        List<String> a = new ArrayList<>(), b = new ArrayList<>();
        Matcher m = SpellSuggester.WORD.matcher(HustSearch.nfc(original));
        while (m.find()) a.add(SpellSuggester.fold(m.group()));
        m = SpellSuggester.WORD.matcher(HustSearch.nfc(corrected));
        while (m.find()) b.add(SpellSuggester.fold(m.group()));
        if (a.size() != b.size() || a.isEmpty()) return false;
        int changed = 0;
        for (int i = 0; i < a.size(); i++) {
            if (a.get(i).equals(b.get(i))) continue;
            changed++;
            if (distance(a.get(i), b.get(i)) > (a.get(i).length() <= 4 ? 1 : 2)) return false;
        }
        if (changed == 0) return true;
        if (a.size() == 1 && a.get(0).length() < 4) return false;
        return changed <= Math.max(1, a.size() / 2);
    }

    com.fasterxml.jackson.databind.JsonNode report(IndexSearcher searcher) throws IOException {
        String stored = ((DirectoryReader) searcher.getIndexReader()).getIndexCommit().getUserData().get("report");
        return stored == null ? HustSearch.JSON.createObjectNode() : HustSearch.JSON.readTree(stored);
    }

    static Map<String,String> parameters(URI uri) {
        Map<String,String> out = new HashMap<>();
        String query = uri.getRawQuery();
        if (query != null) for (String part : query.split("&")) {
            String[] pair = part.split("=", 2);
            out.put(URLDecoder.decode(pair[0], StandardCharsets.UTF_8),
                pair.length == 1 ? "" : URLDecoder.decode(pair[1], StandardCharsets.UTF_8));
        }
        return out;
    }

    static int number(Map<String,String> p, String key, int fallback, int max) {
        try {
            int n = Integer.parseInt(p.getOrDefault(key, Integer.toString(fallback)));
            if (n < 1 || n > max) throw new NumberFormatException();
            return n;
        } catch (NumberFormatException e) { throw new IllegalArgumentException("Giá trị " + key + " không hợp lệ."); }
    }

    Map<String,Object> stats(IndexSearcher searcher) throws Exception {
        var saved = report(searcher);
        Map<String,Object> data = new LinkedHashMap<>();
        data.put("documents", searcher.getIndexReader().numDocs());
        data.put("unique_documents", saved.path("unique_search_results").asInt(searcher.getIndexReader().numDocs()));
        data.put("indexed_at", saved.path("created_at").asText());
        data.put("segmentation", saved.path("word_segmentation").asText());
        List<Map<String,Object>> domains = new ArrayList<>();
        saved.path("domains").fields().forEachRemaining(e ->
            domains.add(Map.of("host", e.getKey(), "count", e.getValue().asInt())));
        domains.sort(Comparator.comparing(d -> (String)d.get("host")));
        data.put("domains", domains);
        return data;
    }

    static Query filter(String host, String type) {
        if (host.isEmpty() && type.equals("all")) return null;
        BooleanQuery.Builder f = new BooleanQuery.Builder().add(new MatchAllDocsQuery(), BooleanClause.Occur.FILTER);
        if (!host.isEmpty()) f.add(new TermQuery(new Term("domain", host)), BooleanClause.Occur.FILTER);
        if (type.equals("other")) {
            f.add(new TermQuery(new Term("file_type", "html")), BooleanClause.Occur.MUST_NOT);
            f.add(new TermQuery(new Term("file_type", "pdf")), BooleanClause.Occur.MUST_NOT);
        } else if (!type.equals("all")) f.add(new TermQuery(new Term("file_type", type)), BooleanClause.Occur.FILTER);
        return f.build();
    }

    static Query filtered(Query base, Query filter) {
        if (filter == null) return base;
        return new BooleanQuery.Builder().add(base, BooleanClause.Occur.MUST).add(filter, BooleanClause.Occur.FILTER).build();
    }

    Map<String,Object> search(IndexSearcher searcher, Map<String,String> p, boolean export) throws Exception {
        long start = System.nanoTime();
        String text = p.getOrDefault("q", "").strip();
        if (text.isEmpty() || text.length() > 300)
            throw new IllegalArgumentException("Nhập từ khóa từ 1 đến 300 ký tự.");
        String mode = p.getOrDefault("mode", "all");
        if (!Set.of("all", "any", "phrase").contains(mode))
            throw new IllegalArgumentException("Chế độ tìm kiếm không hợp lệ.");
        int page = export ? 1 : number(p, "page", 1, 1000);
        int size = export ? 1000 : number(p, "size", 10, 50);
        String host = p.getOrDefault("domain", "").strip().toLowerCase(Locale.ROOT);
        if (!host.isEmpty() && !report(searcher).path("domains").has(host))
            throw new IllegalArgumentException("Website không có trong kho dữ liệu.");
        String type = p.getOrDefault("type", "all");
        if (!Set.of("all", "html", "pdf", "other").contains(type))
            throw new IllegalArgumentException("Loại tài liệu không hợp lệ.");
        ensureNlp(searcher);
        Query filter = filter(host, type);
        boolean exact = p.getOrDefault("exact", "").equals("1");
        // syn=0 turns synonym expansion off; prf=1 turns pseudo-relevance feedback on.
        Synonyms dictionary = flag(p, "syn", true) ? synonyms : null;
        boolean feedback = flag(p, "prf", false);
        String original = text;
        List<Map<String,Object>> used = new ArrayList<>();
        Query main = HustSearch.query(text, analyzer, false, mode, true, dictionary, used);
        DistinctResults grouped = DistinctResults.collect(searcher, filtered(main, filter));
        // Spelling: suggest when the correction finds more; if nothing matched, show its results directly.
        SpellSuggester.Result suggestion = export ? null : spell.suggest(searcher, filter, text, mode, analyzer);
        long suggestionHits = 0;
        if (suggestion != null && !plausibleCorrection(text, suggestion.text)) suggestion = null;
        if (suggestion != null) {
            suggestionHits = SpellSuggester.count(searcher, filter, suggestion.text, mode, analyzer);
            long originalHits = grouped.matchedDocuments;
            if (suggestionHits == 0 || (suggestion.typo && suggestionHits <= originalHits)) suggestion = null;
        }
        boolean corrected = false;
        if (suggestion != null && grouped.matchedDocuments == 0 && !exact && suggestionHits >= AUTO_MIN_HITS) {
            text = suggestion.text; corrected = true;
            used.clear();
            main = HustSearch.query(text, analyzer, false, mode, true, dictionary, used);
            grouped = DistinctResults.collect(searcher, filtered(main, filter));
        }
        // Rocchio feedback: top results taken as relevant, their terms reorder the same matches.
        Feedback.Expansion expansion = feedback ? Feedback.expand(searcher, grouped, text, analyzer) : null;
        if (expansion != null) grouped = DistinctResults.collect(searcher, filtered(Feedback.combine(main, expansion), filter));
        int total = grouped.groups.size();
        int offset = (page - 1) * size;
        List<Map<String,Object>> results = new ArrayList<>();
        if (offset < total) {
            for (int i = offset; i < Math.min(offset + size, total); i++) {
                DistinctResults.Group hit = grouped.groups.get(i);
                Document d = searcher.storedFields().document(hit.doc);
                Map<String,Object> item = document(d, false);
                item.put("rank", i + 1); item.put("score", hit.score);
                item.put("duplicate_count", hit.copies); item.put("dedup_key", hit.key);
                item.put("snippet", HustSearch.snippet(HustSearch.bodyOrDesc(d), text, analyzer));
                results.add(item);
            }
        }
        Map<String,Object> response = new LinkedHashMap<>();
        response.put("query", text); response.put("total_hits", total);
        response.put("phrases", new HustSearch.ParsedQuery(text).phrases);
        response.put("corrected_from", corrected ? original : null);
        response.put("suggestion", corrected || suggestion == null ? null : suggestion.text);
        response.put("synonyms", used);
        response.put("feedback", feedback);
        response.put("expansion", expansion == null ? List.of() : expansion.terms);
        response.put("matched_documents", grouped.matchedDocuments);
        response.put("duplicates_hidden", grouped.matchedDocuments - total);
        response.put("page", page); response.put("size", size);
        response.put("pages", (total + size - 1) / size);
        response.put("results", results);
        response.put("elapsed_ms", Math.round((System.nanoTime() - start) / 1e6));
        response.put("export_limit", 1000);
        response.put("export_truncated", export && total > size);
        return response;
    }

    Map<String,Object> document(Document d, boolean full) {
        Map<String,Object> item = new LinkedHashMap<>();
        for (String field : List.of("id", "title", "url", "domain", "published_at", "file_type"))
            item.put(field, Optional.ofNullable(d.get(field)).orElse(""));
        // Third part of the search text: description from pages linking here.
        String desc = Optional.ofNullable(d.get("anchor")).orElse("");
        item.put("desc", full ? desc : desc.substring(0, Math.min(desc.length(), 300)));
        if (full) {
            String content = Optional.ofNullable(d.get("content")).orElse("");
            item.put("content", content.substring(0, Math.min(content.length(), 200000)));
            item.put("truncated", content.length() > 200000);
        }
        return item;
    }

    static void send(HttpExchange e, int status, String type, byte[] bytes) throws IOException {
        e.getResponseHeaders().set("Content-Type", type);
        e.getResponseHeaders().set("X-Content-Type-Options", "nosniff");
        e.getResponseHeaders().set("Referrer-Policy", "no-referrer");
        e.getResponseHeaders().set("Cache-Control", "no-cache");
        e.getResponseHeaders().set("Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'");
        e.sendResponseHeaders(status, bytes.length);
        try (OutputStream out = e.getResponseBody()) { out.write(bytes); }
    }

    static void json(HttpExchange e, int status, Object value) throws IOException {
        send(e, status, "application/json; charset=utf-8", HustSearch.JSON.writeValueAsBytes(value));
    }

    @SuppressWarnings("unchecked")
    void handle(HttpExchange e) throws IOException {
        try {
            if (!e.getRequestMethod().equals("GET")) {
                e.getResponseHeaders().set("Allow", "GET");
                json(e, 405, Map.of("error", "Chỉ hỗ trợ GET.")); return;
            }
            if (e.getRequestURI().toString().length() > 4096) {
                json(e, 414, Map.of("error", "Đường dẫn quá dài.")); return;
            }
            String path = e.getRequestURI().getPath();
            if (path.startsWith("/api/")) {
                IndexSearcher searcher = acquire();
                try {
                    Map<String,String> p = parameters(e.getRequestURI());
                    switch (path) {
                        case "/api/health": json(e, 200, Map.of("status", "ok", "documents", searcher.getIndexReader().numDocs())); break;
                        case "/api/stats": json(e, 200, stats(searcher)); break;
                        case "/api/search": json(e, 200, search(searcher, p, false)); break;
                        case "/api/suggest": {
                            String prefix = p.getOrDefault("q", "");
                            if (prefix.length() > 100) throw new IllegalArgumentException("Tiền tố quá dài.");
                            long t0 = System.nanoTime();
                            List<Map<String,Object>> items = keywords.suggest(searcher.getIndexReader(), synonyms, prefix, number(p, "size", 8, 20));
                            Map<String,Object> out = new LinkedHashMap<>();
                            out.put("query", prefix); out.put("suggestions", items);
                            out.put("elapsed_ms", Math.round((System.nanoTime() - t0) / 1e6));
                            json(e, 200, out); break;
                        }
                        case "/api/export": {
                            String format = p.getOrDefault("format", "json");
                            if (!Set.of("csv", "json").contains(format)) throw new IllegalArgumentException("Định dạng không hợp lệ.");
                            Map<String,Object> result = search(searcher, p, true);
                            e.getResponseHeaders().set("Content-Disposition", "attachment; filename=\"hust-results." + format + "\"");
                            if (format.equals("json")) json(e, 200, result);
                            else {
                                StringBuilder csv = new StringBuilder("\ufeffrank,score,title,url,domain,published_at,snippet\r\n");
                                for (Map<String,Object> item : (List<Map<String,Object>>) result.get("results")) {
                                    List<String> cells = new ArrayList<>();
                                    for (String field : List.of("rank", "score", "title", "url", "domain", "published_at", "snippet"))
                                        cells.add(HustSearch.csvCell(String.valueOf(item.get(field))));
                                    csv.append(String.join(",", cells)).append("\r\n");
                                }
                                send(e, 200, "text/csv; charset=utf-8", csv.toString().getBytes(StandardCharsets.UTF_8));
                            }
                            break;
                        }
                        case "/api/document": {
                            String id = p.getOrDefault("id", "");
                            if (!id.matches("[a-f0-9]{64}")) throw new IllegalArgumentException("Mã tài liệu không hợp lệ.");
                            TopDocs found = searcher.search(new TermQuery(new Term("id", id)), 1);
                            if (found.scoreDocs.length == 0) json(e, 404, Map.of("error", "Không tìm thấy tài liệu."));
                            else json(e, 200, document(searcher.storedFields().document(found.scoreDocs[0].doc), true));
                            break;
                        }
                        default: json(e, 404, Map.of("error", "Đường dẫn không tồn tại."));
                    }
                } finally { manager.release(searcher); }
            } else {
                Map<String,String> files = Map.of("/", "index.html", "/app.js", "app.js", "/style.css", "style.css", "/favicon.svg", "favicon.svg");
                String file = files.get(path);
                if (file == null || !Files.isRegularFile(web.resolve(file))) {
                    json(e, 404, Map.of("error", "Không tìm thấy trang.")); return;
                }
                String type = file.endsWith(".css") ? "text/css" : file.endsWith(".js") ? "text/javascript" : file.endsWith(".svg") ? "image/svg+xml" : "text/html";
                send(e, 200, type + "; charset=utf-8", Files.readAllBytes(web.resolve(file)));
            }
        } catch (IllegalArgumentException | org.apache.lucene.queryparser.classic.ParseException | IndexSearcher.TooManyClauses ex) {
            json(e, 400, Map.of("error", ex.getMessage() == null ? "Truy vấn không hợp lệ." : ex.getMessage()));
        } catch (Exception ex) {
            ex.printStackTrace(System.err);
            json(e, 503, Map.of("error", "Dịch vụ tạm thời chưa sẵn sàng. Vui lòng thử lại."));
        } finally { e.close(); }
    }

    public void close() throws IOException { manager.close(); analyzer.close(); directory.close(); }

    static void serve(Map<String,String> opts) throws Exception {
        int port = number(opts, "--port", 8080, 65535);
        Path web = Paths.get(opts.getOrDefault("--web-root", "web"));
        if (!Files.isRegularFile(web.resolve("index.html"))) throw new FileNotFoundException("Không tìm thấy web/index.html");
        SearchServer app = new SearchServer(Paths.get(opts.getOrDefault("--index", HustSearch.DEFAULT_INDEX)), web,
            opts.containsKey("--synonyms") ? Paths.get(opts.get("--synonyms")) : null);
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", port), 64);
        ExecutorService workers = new ThreadPoolExecutor(4, 8, 30, TimeUnit.SECONDS,
            new ArrayBlockingQueue<>(64), new ThreadPoolExecutor.CallerRunsPolicy());
        server.setExecutor(workers);
        server.createContext("/", app::handle);
        Runtime.getRuntime().addShutdownHook(new Thread(() -> {
            server.stop(1); workers.shutdownNow();
            try { app.close(); } catch (IOException ignored) {}
        }));
        server.start();
        System.out.println("HUST Search: http://127.0.0.1:" + port + " (Ctrl+C để dừng)");
    }
}
