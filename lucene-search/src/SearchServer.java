import com.sun.net.httpserver.*;
import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.time.Instant;
import java.util.*;
import java.util.concurrent.*;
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
    final Path index;
    volatile long refreshed;
    volatile boolean nlpLoaded;
    // Keyword suggestions are built from the index in the background and rebuilt
    // after a new commit; searches never wait for them.
    final ScheduledExecutorService keywordBuilder = Executors.newSingleThreadScheduledExecutor(r -> {
        Thread t = new Thread(r, "keyword-suggester"); t.setDaemon(true); return t;
    });
    volatile KeywordSuggester keywords;
    long keywordsVersion = -1;
    boolean keywordsBuilding;

    SearchServer(Path index, Path web) throws Exception {
        this.web = web.toAbsolutePath().normalize();
        this.index = index.toAbsolutePath().normalize();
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
        try { ensureNlp(searcher); refreshKeywords(searcher); } finally { manager.release(searcher); }
    }

    synchronized void refreshKeywords(IndexSearcher current) {
        long version = ((DirectoryReader) current.getIndexReader()).getVersion();
        if (version == keywordsVersion || keywordsBuilding) return;
        keywordsBuilding = true;
        keywordBuilder.execute(() -> {
            long built = version;
            KeywordSuggester fresh = null;
            try {
                IndexSearcher searcher = manager.acquire();
                try {
                    built = ((DirectoryReader) searcher.getIndexReader()).getVersion();
                    long start = System.nanoTime();
                    // Reuse the word segmentation cache written when the index was built.
                    Path cache = index.getParent() == null ? null : index.getParent().resolve("search-output").resolve("nlp-cache");
                    fresh = new KeywordSuggester(searcher, HustSearch.segmenter, cache != null && Files.isDirectory(cache) ? cache : null);
                    System.out.println("Keyword suggestions: " + fresh.candidates + " phrases in "
                        + Math.round((System.nanoTime() - start) / 1e6) + " ms");
                } finally { manager.release(searcher); }
                KeywordSuggester old = keywords;
                keywords = fresh;
                // Requests still using the old suggester finish before it is closed.
                if (old != null) keywordBuilder.schedule(() -> { try { old.close(); } catch (IOException ignored) {} }, 30, TimeUnit.SECONDS);
            } catch (Exception ex) {
                ex.printStackTrace(System.err);
            } finally {
                synchronized (this) { keywordsVersion = built; keywordsBuilding = false; }
            }
        });
    }

    Map<String,Object> suggest(IndexSearcher searcher, Map<String,String> p) throws IOException {
        String text = p.getOrDefault("q", "").strip();
        if (text.length() > 100) throw new IllegalArgumentException("Gợi ý chỉ nhận tối đa 100 ký tự.");
        int size = number(p, "size", 8, 10);
        refreshKeywords(searcher);
        KeywordSuggester current = keywords;
        // Quoted phrases are searched literally; no completion inside quotes.
        boolean skip = current == null || text.codePointCount(0, text.length()) < 2 || text.matches(".*[\"“”].*");
        Map<String,Object> response = new LinkedHashMap<>();
        response.put("query", text);
        response.put("suggestions", skip ? List.of() : current.lookup(text, size));
        response.put("ready", current != null);
        return response;
    }

    synchronized void ensureNlp(IndexSearcher searcher) throws Exception {
        boolean needed = report(searcher).path("word_segmentation").asText().startsWith("vncorenlp");
        if (needed && !nlpLoaded) { HustSearch.segmenter = new VietnameseSegmenter(); nlpLoaded = true; }
    }

    IndexSearcher acquire() throws IOException {
        long now = System.nanoTime();
        if (now - refreshed > TimeUnit.SECONDS.toNanos(3)) {
            manager.maybeRefresh(); refreshed = now;
        }
        return manager.acquire();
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
        // Unaccented query with a confident accented form ("hong hoc" -> "hỏng hóc"):
        // rank as if typed with accents, still matching every unaccented result.
        String accentHint = ContextSpelling.restoreAccents(searcher, text, analyzer, host, type);
        Query base = HustSearch.query(text, analyzer, false, mode, accentHint);
        BooleanQuery.Builder filtered = new BooleanQuery.Builder().add(base, BooleanClause.Occur.MUST);
        if (!host.isEmpty()) filtered.add(new TermQuery(new Term("domain", host)), BooleanClause.Occur.FILTER);
        if (!type.equals("all")) {
            if (type.equals("other")) {
                filtered.add(new TermQuery(new Term("file_type", "html")), BooleanClause.Occur.MUST_NOT);
                filtered.add(new TermQuery(new Term("file_type", "pdf")), BooleanClause.Occur.MUST_NOT);
            } else filtered.add(new TermQuery(new Term("file_type", type)), BooleanClause.Occur.FILTER);
        }
        Query query = filtered.build();
        DistinctResults grouped = DistinctResults.collect(searcher, query);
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
                item.put("snippet", HustSearch.snippet(d.get("content") + "\n" + HustSearch.storedDescription(d), text, analyzer));
                results.add(item);
            }
        }
        Map<String,Object> response = new LinkedHashMap<>();
        response.put("query", text); response.put("total_hits", total);
        response.put("matched_documents", grouped.matchedDocuments);
        response.put("duplicates_hidden", grouped.matchedDocuments - total);
        response.put("page", page); response.put("size", size);
        response.put("pages", (total + size - 1) / size);
        response.put("results", results);
        response.put("ranked_with_accents", accentHint);
        String corrected = !mode.equals("phrase") ? ContextSpelling.correct(searcher, text, analyzer, host, type) : null;
        String suggestion = corrected != null ? corrected : mode.equals("phrase") ? null : accentHint;
        response.put("suggestion", suggestion);
        // "accent": same words with accents restored; "spelling": a correction.
        // "accent": the query was typed without accents and the suggestion only adds
        // them; anything else (wrong letters, wrong accents) is a spelling correction.
        response.put("suggestion_type", suggestion == null ? null
            : suggestion.equals(accentHint) && corrected == null ? "accent" : "spelling");
        response.put("elapsed_ms", Math.round((System.nanoTime() - start) / 1e6));
        response.put("export_limit", 1000);
        response.put("export_truncated", export && total > size);
        return response;
    }

    Map<String,Object> document(Document d, boolean full) {
        Map<String,Object> item = new LinkedHashMap<>();
        for (String field : List.of("id", "title", "url", "domain", "published_at", "file_type"))
            item.put(field, Optional.ofNullable(d.get(field)).orElse(""));
        item.put("link_only", "true".equals(d.get("link_only")));
        if (full) {
            String content = Optional.ofNullable(d.get("content")).orElse("");
            item.put("content", content.substring(0, Math.min(content.length(), 200000)));
            item.put("truncated", content.length() > 200000);
            String desc = HustSearch.storedDescription(d);
            item.put("desc", desc.substring(0, Math.min(desc.length(), 200000)));
            item.put("desc_truncated", desc.length() > 200000);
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
                        case "/api/suggest": json(e, 200, suggest(searcher, p)); break;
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

    public void close() throws IOException {
        keywordBuilder.shutdownNow();
        if (keywords != null) keywords.close();
        manager.close(); analyzer.close(); directory.close();
    }

    static void serve(Map<String,String> opts) throws Exception {
        int port = number(opts, "--port", 8080, 65535);
        Path web = Paths.get(opts.getOrDefault("--web-root", "web"));
        if (!Files.isRegularFile(web.resolve("index.html"))) throw new FileNotFoundException("Không tìm thấy web/index.html");
        SearchServer app = new SearchServer(Paths.get(opts.getOrDefault("--index", HustSearch.DEFAULT_INDEX)), web);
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
