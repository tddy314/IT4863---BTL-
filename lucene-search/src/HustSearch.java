import java.io.*;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.security.MessageDigest;
import java.text.Normalizer;
import java.time.Instant;
import java.util.*;
import java.util.regex.*;

import com.fasterxml.jackson.core.*;
import com.fasterxml.jackson.databind.*;
import org.apache.lucene.analysis.*;
import org.apache.lucene.analysis.standard.StandardTokenizer;
import org.apache.lucene.analysis.core.WhitespaceTokenizer;
import org.apache.lucene.analysis.miscellaneous.PerFieldAnalyzerWrapper;
import org.apache.lucene.analysis.miscellaneous.ASCIIFoldingFilter;
import org.apache.lucene.analysis.shingle.ShingleFilter;
import org.apache.lucene.document.*;
import org.apache.lucene.index.*;
import org.apache.lucene.queryparser.classic.*;
import org.apache.lucene.search.*;
import org.apache.lucene.search.similarities.BM25Similarity;
import org.apache.lucene.store.*;
import org.apache.lucene.util.BytesRef;

public class HustSearch {
    static final ObjectMapper JSON = new ObjectMapper();
    static final String VERSION = "9.12.3";
    static final String DEFAULT_INDEX = "data/hust/lucene-index";
    static final String DEFAULT_OUTPUT = "data/hust/search-output";
    static VietnameseSegmenter segmenter;
    static final int WORD_BOOST_CHARS = 100_000;
    static final float ACCENT_HINT_NEUTRAL_WEIGHT = .25f;
    static final Pattern NON_WORD = Pattern.compile("[^\\p{L}\\p{N}]+");

    static String duplicateKey(String content) throws Exception {
        // Retain Vietnamese accents and numbers; dates/amounts distinguish articles.
        String normalized = NON_WORD.matcher(nfc(content).toLowerCase(Locale.ROOT)).replaceAll(" ").strip();
        return hash(normalized.isEmpty() ? content : normalized);
    }

    static long sourceQuality(URI uri, String url) {
        long quality = "https".equalsIgnoreCase(uri.getScheme()) ? 10_000 : 0;
        if (uri.getRawQuery() == null) quality += 1_000;
        if (uri.getPath() != null && !uri.getPath().contains("/savefile/")) quality += 100_000;
        return quality - Math.min(url.length(), 999);
    }

    static String segmentedCached(String text, Path cache) throws Exception {
        Files.createDirectories(cache);
        Path file = cache.resolve(hash("vncorenlp-1.2-wordforms-chunk8000-v2\n" + text) + ".txt");
        if (Files.isRegularFile(file)) return Files.readString(file, StandardCharsets.UTF_8);
        // Recover genuine word forms from the earlier CoNLL cache without
        // spending CPU re-annotating unchanged source documents.
        Path legacy = cache.resolve(hash("vncorenlp-1.2-wseg-chunk8000-v1\n" + text) + ".txt");
        String result = null;
        if (Files.isRegularFile(legacy)) {
            Matcher matches = Pattern.compile("(?:^|\\s)\\d+\\t([^\\t\\r\\n]+)\\t")
                .matcher(Files.readString(legacy, StandardCharsets.UTF_8));
            StringBuilder forms = new StringBuilder();
            while (matches.find()) {
                String token = matches.group(1);
                if (token.codePoints().anyMatch(Character::isLetterOrDigit)) forms.append(token).append(' ');
            }
            if (forms.length() > 0) result = forms.toString().trim();
        }
        if (result == null) result = segmenter.segment(text);
        Path tmp = Files.createTempFile(cache, "segment-", ".tmp");
        try {
            Files.writeString(tmp, result, StandardCharsets.UTF_8);
            Files.move(tmp, file, StandardCopyOption.REPLACE_EXISTING);
        } finally { Files.deleteIfExists(tmp); }
        return result;
    }

    // The same analysis is used for documents and queries. This is syllable/token
    // analysis, not Vietnamese dictionary-based word segmentation.
    static Analyzer analyzer() {
        Analyzer syllables = new Analyzer(Analyzer.PER_FIELD_REUSE_STRATEGY) {
            protected TokenStreamComponents createComponents(String field) {
                StandardTokenizer tokenizer = new StandardTokenizer();
                TokenStream stream = new LowerCaseFilter(tokenizer);
                if (!field.endsWith("_exact") && !field.equals("spell_context")) stream = new ASCIIFoldingFilter(stream);
                if (field.equals("spell_context")) {
                    ShingleFilter shingles = new ShingleFilter(stream, 2, 2);
                    shingles.setOutputUnigrams(false);
                    stream = shingles;
                }
                return new TokenStreamComponents(tokenizer, stream);
            }
            public int getPositionIncrementGap(String field) { return 100; }
        };
        Analyzer words = new Analyzer() {
            protected TokenStreamComponents createComponents(String field) {
                WhitespaceTokenizer tokenizer = new WhitespaceTokenizer();
                return new TokenStreamComponents(tokenizer,
                    new ASCIIFoldingFilter(new LowerCaseFilter(tokenizer)));
            }
            public int getPositionIncrementGap(String field) { return 100; }
        };
        return new PerFieldAnalyzerWrapper(syllables, Map.of("title_words", words, "content_words", words, "desc_words", words));
    }

    static String nfc(String s) { return Normalizer.normalize(s, Normalizer.Form.NFC); }
    static String value(JsonNode r, String key) { return r.path(key).asText("").trim(); }
    static String hash(String text) throws Exception {
        byte[] bytes = MessageDigest.getInstance("SHA-256").digest(text.getBytes(StandardCharsets.UTF_8));
        StringBuilder out = new StringBuilder();
        for (byte b : bytes) out.append(String.format("%02x", b & 255));
        return out.toString();
    }
    static void writeJson(Path path, Object value) throws IOException {
        Path absolute = path.toAbsolutePath();
        Files.createDirectories(absolute.getParent());
        Path tmp = Files.createTempFile(absolute.getParent(), "export-", ".tmp");
        try {
            JSON.writerWithDefaultPrettyPrinter().writeValue(tmp.toFile(), value);
            Files.move(tmp, absolute, StandardCopyOption.REPLACE_EXISTING);
        } finally { Files.deleteIfExists(tmp); }
    }
    static String csv(String s) { return "\"" + s.replace("\"", "\"\"") + "\""; }
    static String csvCell(String s) {
        // Treat source text as data when the CSV is opened by spreadsheet software.
        if (!s.isEmpty() && "=+-@\t\r\n".indexOf(s.charAt(0)) >= 0) s = "'" + s;
        return csv(s);
    }
    static Map<String,String> options(String[] args) {
        Map<String,String> out = new HashMap<>();
        for (int i = 1; i < args.length; i++) {
            String key = args[i];
            if (!key.startsWith("--")) throw new IllegalArgumentException("Expected --option: " + key);
            if (key.equals("--syntax")) out.put(key, "true");
            else {
                if (++i == args.length) throw new IllegalArgumentException("Missing value for " + key);
                out.put(key, args[i]);
            }
        }
        Set<String> allowed = new HashSet<>(Arrays.asList("--index", "--output"));
        if (args[0].equals("index")) allowed.addAll(Arrays.asList("--input", "--segmentation"));
        if (args[0].equals("search")) allowed.addAll(Arrays.asList("--query", "--top", "--domain", "--syntax"));
        if (args[0].equals("serve")) allowed.addAll(Arrays.asList("--port", "--web-root"));
        for (String key : out.keySet())
            if (!allowed.contains(key)) throw new IllegalArgumentException("Unknown option: " + key);
        return out;
    }

    interface RecordConsumer { void accept(JsonNode record) throws Exception; }
    static void records(Path input, RecordConsumer consumer) throws Exception {
        // Stream either a JSON array or consecutive root objects (JSONL).
        JsonFactory factory = JsonFactory.builder().streamReadConstraints(
            StreamReadConstraints.builder().maxStringLength(100_000_000).build()).build();
        try (JsonParser parser = factory.createParser(input.toFile())) {
            parser.setCodec(JSON);
            JsonToken token = parser.nextToken();
            boolean array = token == JsonToken.START_ARRAY;
            if (array) token = parser.nextToken();
            while (token != null && token != JsonToken.END_ARRAY) {
                if (token != JsonToken.START_OBJECT) throw new IOException("Each record must be an object");
                JsonNode row = parser.readValueAsTree();
                consumer.accept(row);
                token = parser.nextToken();
            }
            if (array && token != JsonToken.END_ARRAY) throw new IOException("Incomplete JSON array");
            if (array && parser.nextToken() != null) throw new IOException("Unexpected data after JSON array");
        }
    }

    static void build(Map<String,String> opts) throws Exception {
        Path input = Paths.get(opts.getOrDefault("--input", "data/hust/documents.jsonl"));
        if (!Files.isRegularFile(input)) throw new FileNotFoundException(input.toString());
        Path index = Paths.get(opts.getOrDefault("--index", DEFAULT_INDEX));
        Path output = Paths.get(opts.getOrDefault("--output", DEFAULT_OUTPUT));
        long started = System.nanoTime();
        String segmentation = opts.getOrDefault("--segmentation", "auto");
        if (!Set.of("auto", "none", "vncorenlp").contains(segmentation))
            throw new IllegalArgumentException("--segmentation: auto, none or vncorenlp");
        if (segmentation.equals("vncorenlp") || (segmentation.equals("auto") &&
                Files.isRegularFile(Paths.get(".tools/vncorenlp/models/wordsegmenter/wordsegmenter.rdr"))))
            segmenter = new VietnameseSegmenter();
        Map<String,Object> report = new LinkedHashMap<>();
        long[] counts = new long[6]; // read, indexed, duplicate URL, invalid, blank, limited word boost
        long[] introductionCounts = new long[3]; // with desc, link-only, nonblank body
        Set<String> urls = new HashSet<>(), contentHashes = new HashSet<>(), searchGroups = new HashSet<>();
        Map<String,Integer> hosts = new TreeMap<>();
        Files.createDirectories(output);
        Path manifestTmp = Files.createTempFile(output, "documents-", ".jsonl.tmp");
        try (Analyzer analysis = analyzer(); Directory directory = FSDirectory.open(index)) {
            IndexWriterConfig config = new IndexWriterConfig(analysis);
            config.setOpenMode(IndexWriterConfig.OpenMode.CREATE);
            config.setCommitOnClose(false);
            config.setSimilarity(new BM25Similarity());
            try (IndexWriter writer = new IndexWriter(directory, config);
                 BufferedWriter manifest = Files.newBufferedWriter(manifestTmp, StandardCharsets.UTF_8)) {
                records(input, r -> {
                    counts[0]++;
                    String url = value(r, "final_url");
                    if (url.isEmpty()) url = value(r, "url");
                    URI uri;
                    // Legacy HUST links contain spaces and backslashes in paths.
                    // Escape these for validation, retaining the original source URL.
                    try { uri = URI.create(url.replace("\\", "%5C").replace(" ", "%20")); }
                    catch (IllegalArgumentException exc) { counts[3]++; return; }
                    String host = uri.getHost();
                    String scheme = uri.getScheme();
                    if (host == null || uri.getUserInfo() != null ||
                        !("https".equalsIgnoreCase(scheme) || "http".equalsIgnoreCase(scheme))) {
                        counts[3]++; return;
                    }
                    host = host.toLowerCase(Locale.ROOT);
                    if (!(host.equals("hust.edu.vn") || host.endsWith(".hust.edu.vn"))) {
                        counts[3]++; return;
                    }
                    String content = nfc(value(r, "content"));
                    String desc = nfc(value(r, "desc"));
                    String title = nfc(value(r, "title"));
                    if (content.isEmpty() && desc.isEmpty()) { counts[4]++; return; }
                    if (!urls.add(url)) { counts[2]++; return; }
                    String id = hash(url);
                    Document document = new Document();
                    document.add(new StringField("id", id, Field.Store.YES));
                    document.add(new StringField("url", url, Field.Store.YES));
                    document.add(new StringField("domain", host, Field.Store.YES));
                    document.add(new TextField("title", title, Field.Store.YES));
                    document.add(new TextField("content", content, Field.Store.YES));
                    document.add(new StoredField("desc_display", desc));
                    List<String> introductions = new ArrayList<>();
                    JsonNode parts = r.path("desc_parts");
                    if (parts.isArray()) for (JsonNode part : parts) {
                        if (!part.asText().isBlank()) introductions.add(nfc(part.asText()));
                    }
                    else if (!desc.isEmpty()) introductions.addAll(Arrays.asList(desc.split("\\R+")));
                    document.add(new TextField("title_exact", title, Field.Store.NO));
                    document.add(new TextField("content_exact", content, Field.Store.NO));
                    for (String introduction : introductions) {
                        document.add(new TextField("desc", introduction, Field.Store.NO));
                        document.add(new TextField("desc_exact", introduction, Field.Store.NO));
                        document.add(new TextField("spell_context", introduction, Field.Store.NO));
                    }
                    document.add(new TextField("spell_context", title, Field.Store.NO));
                    document.add(new TextField("spell_context", content, Field.Store.NO));
                    document.add(new StoredField("link_only", r.path("link_only").asBoolean() ? "true" : "false"));
                    if (!desc.isEmpty()) introductionCounts[0]++;
                    if (r.path("link_only").asBoolean()) introductionCounts[1]++;
                    String duplicateKey = content.isEmpty() ? "url:" + id : duplicateKey(content);
                    document.add(new StringField("duplicate_key", duplicateKey, Field.Store.YES));
                    document.add(new SortedDocValuesField("duplicate_key", new BytesRef(duplicateKey)));
                    document.add(new NumericDocValuesField("source_quality", sourceQuality(uri, url)));
                    searchGroups.add(duplicateKey);
                    if (segmenter != null) {
                        int end = Math.min(content.length(), WORD_BOOST_CHARS);
                        if (end < content.length()) {
                            counts[5]++;
                            if (Character.isHighSurrogate(content.charAt(end - 1))) end--;
                        }
                        Path cache = output.resolve("nlp-cache");
                        document.add(new TextField("title_words", segmentedCached(title, cache), Field.Store.NO));
                        document.add(new TextField("content_words", segmentedCached(content.substring(0, end), cache), Field.Store.NO));
                        int remaining = WORD_BOOST_CHARS;
                        for (String introduction : introductions) {
                            if (remaining <= 0) break;
                            String part = introduction.substring(0, Math.min(introduction.length(), remaining));
                            if (!part.isEmpty() && Character.isHighSurrogate(part.charAt(part.length() - 1))) part = part.substring(0, part.length() - 1);
                            document.add(new TextField("desc_words", segmentedCached(part, cache), Field.Store.NO));
                            remaining -= part.length();
                        }
                    }
                    String published = value(r, "published_at");
                    document.add(new StoredField("published_at", published));
                    String fileType = value(r, "file_type").toLowerCase(Locale.ROOT);
                    if (fileType.isEmpty()) fileType = uri.getPath() != null && uri.getPath().toLowerCase(Locale.ROOT).endsWith(".pdf") ? "pdf" : "html";
                    document.add(new StringField("file_type", fileType, Field.Store.YES));
                    writer.addDocument(document);
                    if (!content.isEmpty()) {
                        contentHashes.add(hash(content));
                        introductionCounts[2]++;
                    }
                    hosts.merge(host, 1, Integer::sum);
                    counts[1]++;
                    Map<String,Object> item = new LinkedHashMap<>();
                    item.put("id", id); item.put("url", url); item.put("title", title);
                    item.put("domain", host); item.put("published_at", published);
                    manifest.write(JSON.writeValueAsString(item)); manifest.newLine();
                    if (counts[1] % 500 == 0) System.err.println("Indexed " + counts[1] + " documents");
                });
                manifest.flush();
                report.put("created_at", Instant.now().toString());
                report.put("lucene_version", VERSION);
                report.put("input", input.toAbsolutePath().toString());
                report.put("index", index.toAbsolutePath().toString());
                report.put("records_read", counts[0]); report.put("indexed_documents", counts[1]);
                report.put("duplicate_final_urls_skipped", counts[2]);
                report.put("invalid_or_out_of_scope_skipped", counts[3]);
                report.put("blank_content_skipped", counts[4]);
                report.put("documents_with_desc", introductionCounts[0]);
                report.put("link_only_documents", introductionCounts[1]);
                report.put("unique_contents", contentHashes.size());
                report.put("content_duplicates_retained", introductionCounts[2] - contentHashes.size());
                report.put("unique_search_results", searchGroups.size());
                report.put("search_duplicates_grouped", counts[1] - searchGroups.size());
                report.put("result_deduplication", "normalized full content; collapse after filters, before pagination/export");
                report.put("domains", hosts);
                report.put("analyzer", "NFC -> StandardTokenizer -> LowerCaseFilter -> ASCIIFoldingFilter");
                report.put("word_segmentation", segmenter == null ? "not_applied; Vietnamese syllable/token analysis" : "vncorenlp; syllable fields with segmented-word ranking boost");
                report.put("schema_version", 5);
                report.put("segmented_boost_max_chars", WORD_BOOST_CHARS);
                report.put("documents_with_limited_word_boost", counts[5]);
                report.put("segmented_analyzer", segmenter == null ? "not_applied" : "VnCoreNLP wseg -> WhitespaceTokenizer -> LowerCaseFilter -> ASCIIFoldingFilter");
                report.put("ranking", "BM25; title boost 3, content boost 1, desc boost 0.5; in-order adjacent phrase boost 2" + (segmenter == null ? "" : "; segmented query boost 0.4"));
                report.put("accent_ranking", "accented terms boost 1.5, accented phrase boost 2; unaccented retrieval retained");
                report.put("spelling", "corpus unigram/bigram evidence; conservative suggestions, no automatic replacement");
                writer.setLiveCommitData(Collections.singletonMap("report", JSON.writeValueAsString(report)).entrySet());
                writer.commit();
            }
            Files.move(manifestTmp, output.resolve("indexed_documents.jsonl"), StandardCopyOption.REPLACE_EXISTING);
            report.putAll(indexStats(directory));
            exportTerms(directory, output.resolve("terms.csv"));
            report.put("elapsed_seconds", (System.nanoTime() - started) / 1e9);
            writeJson(output.resolve("index_report.json"), report);
            System.out.println(JSON.writeValueAsString(report));
        } finally { Files.deleteIfExists(manifestTmp); }
    }

    static Map<String,Object> indexStats(Directory directory) throws Exception {
        Map<String,Object> stats = new LinkedHashMap<>();
        try (DirectoryReader reader = DirectoryReader.open(directory)) {
            stats.put("num_docs", reader.numDocs());
            Map<String,Object> fields = new LinkedHashMap<>();
            for (String name : Arrays.asList("title", "content", "desc", "title_words", "content_words", "desc_words", "title_exact", "content_exact", "desc_exact", "spell_context")) {
                Terms terms = MultiTerms.getTerms(reader, name);
                Map<String,Object> item = new LinkedHashMap<>();
                long unique = terms == null ? 0 : terms.size();
                if (unique < 0) {
                    unique = 0; TermsEnum iterator = terms.iterator();
                    while (iterator.next() != null) unique++;
                }
                item.put("unique_terms", unique);
                item.put("total_term_frequency", terms == null ? 0 : terms.getSumTotalTermFreq());
                fields.put(name, item);
            }
            stats.put("fields", fields);
        }
        long bytes = 0;
        for (String name : directory.listAll()) bytes += directory.fileLength(name);
        stats.put("index_bytes", bytes);
        return stats;
    }
    static void exportTerms(Directory directory, Path path) throws Exception {
        try (DirectoryReader reader = DirectoryReader.open(directory);
             BufferedWriter out = Files.newBufferedWriter(path, StandardCharsets.UTF_8)) {
            out.write("\ufefffield,term,document_frequency,total_term_frequency\n");
            for (String field : Arrays.asList("title", "content", "desc", "title_words", "content_words", "desc_words")) {
                Terms terms = MultiTerms.getTerms(reader, field);
                if (terms == null) continue;
                TermsEnum iterator = terms.iterator(); BytesRef term;
                while ((term = iterator.next()) != null) {
                    out.write(csv(field) + "," + csvCell(term.utf8ToString()) + "," + iterator.docFreq()
                        + "," + iterator.totalTermFreq() + "\n");
                }
            }
        }
    }
    static String snippet(String content, String query, Analyzer analysis) throws Exception {
        Set<String> tokens = new LinkedHashSet<>();
        try (TokenStream stream = analysis.tokenStream("content", nfc(query))) {
            org.apache.lucene.analysis.tokenattributes.CharTermAttribute term =
                stream.addAttribute(org.apache.lucene.analysis.tokenattributes.CharTermAttribute.class);
            stream.reset(); while (stream.incrementToken()) tokens.add(term.toString()); stream.end();
        }
        int offset = 0;
        try (TokenStream stream = analysis.tokenStream("content", content)) {
            org.apache.lucene.analysis.tokenattributes.CharTermAttribute term =
                stream.addAttribute(org.apache.lucene.analysis.tokenattributes.CharTermAttribute.class);
            org.apache.lucene.analysis.tokenattributes.OffsetAttribute position =
                stream.addAttribute(org.apache.lucene.analysis.tokenattributes.OffsetAttribute.class);
            stream.reset();
            while (stream.incrementToken()) if (tokens.contains(term.toString())) {
                offset = Math.max(0, position.startOffset() - 90); break;
            }
            stream.end();
        }
        int end = Math.min(content.length(), offset + 360);
        return (offset > 0 ? "…" : "") + content.substring(offset, end).replaceAll("\\s+", " ")
            + (end < content.length() ? "…" : "");
    }
    static Query query(String text, Analyzer analysis, boolean syntax, String mode) throws Exception {
        return query(text, analysis, syntax, mode, null);
    }
    /**
     * accentHint: for a query typed without accents, its accented form restored
     * from collection evidence (ContextSpelling.restoreAccents), e.g. "hong hoc" ->
     * "hỏng hóc". It only adds the accent-exact ranking boosts; matching still uses
     * the text as typed, so no result is lost.
     */
    static Query query(String text, Analyzer analysis, boolean syntax, String mode, String accentHint) throws Exception {
        text = nfc(text).replace('“', '"').replace('”', '"');
        if (!syntax && text.indexOf('"') >= 0) {
            if (text.chars().filter(c -> c == '"').count() % 2 != 0)
                throw new IllegalArgumentException("Thiếu dấu ngoặc kép đóng cụm từ.");
            BooleanQuery.Builder clauses = new BooleanQuery.Builder();
            Matcher chunks = Pattern.compile("\"([^\"]*)\"|([^\"]+)").matcher(text);
            while (chunks.find()) {
                String chunk = chunks.group(1) != null ? chunks.group(1) : chunks.group(2);
                if (chunk.isBlank()) continue;
                clauses.add(query(chunk.strip(), analysis, false, chunks.group(1) != null ? "phrase" : mode),
                    mode.equals("any") ? BooleanClause.Occur.SHOULD : BooleanClause.Occur.MUST);
            }
            return clauses.build();
        }
        MultiFieldQueryParser parser = new MultiFieldQueryParser(new String[]{"title", "content", "desc"},
            analysis, Map.of("title", 3f, "content", 1f, "desc", .5f));
        parser.setDefaultOperator(mode.equals("any") ? QueryParser.Operator.OR : QueryParser.Operator.AND);
        String escaped = QueryParser.escape(nfc(text));
        Query base = parser.parse(syntax ? nfc(text) : mode.equals("phrase") ? "\"" + escaped + "\"" : escaped);
        // Keep the syllable query mandatory: unaccented queries must still match,
        // even when segmentation differs from the accented source document.
        // With a confident accent hint, the accent-neutral match still decides which
        // documents match, but weighs less in the ranking than the accented form:
        // otherwise "Hồng" in a short title outranks "hỏng hóc" in a long document.
        boolean hinted = accentHint != null && !syntax
            && ContextSpelling.fold(text).equals(text.toLowerCase(Locale.ROOT));
        BooleanQuery.Builder ranked = new BooleanQuery.Builder()
            .add(hinted ? new BoostQuery(base, ACCENT_HINT_NEUTRAL_WEIGHT) : base, BooleanClause.Occur.MUST);
        // Words adjacent and in the typed order rank higher, with or without accents:
        // "hoc sinh" prefers "học sinh" over "Sinh học".
        if (!syntax && !mode.equals("phrase") && Arrays.stream(NON_WORD.split(text.strip())).filter(t -> !t.isEmpty()).count() > 1)
            ranked.add(new BoostQuery(parser.parse("\"" + escaped + "\""), 2f), BooleanClause.Occur.SHOULD);
        boolean accented = !ContextSpelling.fold(text).equals(text.toLowerCase(Locale.ROOT));
        if (!syntax && (accented || accentHint != null)) {
            String accentEscaped = accented ? escaped : QueryParser.escape(nfc(accentHint));
            MultiFieldQueryParser exact = new MultiFieldQueryParser(new String[]{"title_exact", "content_exact", "desc_exact"},
                analysis, Map.of("title_exact", 3f, "content_exact", 1f, "desc_exact", .5f));
            exact.setDefaultOperator(QueryParser.Operator.AND);
            ranked.add(new BoostQuery(exact.parse(mode.equals("phrase") ? "\"" + accentEscaped + "\"" : accentEscaped), 1.5f), BooleanClause.Occur.SHOULD);
            if (!mode.equals("phrase")) ranked.add(new BoostQuery(exact.parse("\"" + accentEscaped + "\""), 2f), BooleanClause.Occur.SHOULD);
        }
        if (segmenter == null || syntax || mode.equals("phrase")) return ranked.build();
        MultiFieldQueryParser words = new MultiFieldQueryParser(new String[]{"title_words", "content_words", "desc_words"},
            analysis, Map.of("title_words", 3f, "content_words", 1f, "desc_words", .5f));
        words.setDefaultOperator(QueryParser.Operator.AND);
        Query extra = words.parse(QueryParser.escape(segmenter.segment(text)));
        return ranked.add(new BoostQuery(extra, .4f), BooleanClause.Occur.SHOULD).build();
    }
    static String suggestion(IndexSearcher searcher, String text, Analyzer analysis) throws Exception {
        return ContextSpelling.suggest(searcher, text, analysis, "", "all");
    }
    static String storedDescription(Document document) {
        return Optional.ofNullable(document.get("desc_display")).orElse(Optional.ofNullable(document.get("desc")).orElse(""));
    }

    static void search(Map<String,String> opts) throws Exception {
        String text = opts.getOrDefault("--query", "").trim();
        if (text.isEmpty()) throw new IllegalArgumentException("--query must not be empty");
        int limit = Integer.parseInt(opts.getOrDefault("--top", "10"));
        if (limit < 1 || limit > 1000) throw new IllegalArgumentException("--top must be between 1 and 1000");
        Path path = Paths.get(opts.getOrDefault("--index", DEFAULT_INDEX));
        Path output = Paths.get(opts.getOrDefault("--output", DEFAULT_OUTPUT + "/results.json"));
        String domain = opts.getOrDefault("--domain", "").toLowerCase(Locale.ROOT);
        try (Analyzer analysis = analyzer(); Directory directory = FSDirectory.open(path);
             DirectoryReader reader = DirectoryReader.open(directory)) {
            if (reader.getIndexCommit().getUserData().getOrDefault("report", "").contains("vncorenlp"))
                segmenter = new VietnameseSegmenter();
            IndexSearcher searcher = new IndexSearcher(reader);
            searcher.setSimilarity(new BM25Similarity());
            boolean syntax = opts.containsKey("--syntax");
            String accentHint = syntax ? null : ContextSpelling.restoreAccents(searcher, text, analysis, domain, "all");
            Query query = query(text, analysis, syntax, "all", accentHint);
            if (!domain.isEmpty()) query = new BooleanQuery.Builder()
                .add(query, BooleanClause.Occur.MUST)
                .add(new TermQuery(new Term("domain", domain)), BooleanClause.Occur.FILTER).build();
            DistinctResults grouped = DistinctResults.collect(searcher, query);
            int total = grouped.groups.size();
            List<Map<String,Object>> results = new ArrayList<>();
            for (DistinctResults.Group hit : grouped.groups.subList(0, Math.min(limit, total))) {
                Document d = searcher.storedFields().document(hit.doc);
                Map<String,Object> item = new LinkedHashMap<>();
                item.put("rank", results.size() + 1); item.put("score", hit.score);
                item.put("duplicate_count", hit.copies); item.put("dedup_key", hit.key);
                for (String field : Arrays.asList("id", "title", "url", "domain", "published_at", "file_type"))
                    item.put(field, d.get(field));
                item.put("desc", storedDescription(d));
                item.put("snippet", snippet(d.get("content") + "\n" + storedDescription(d), text, analysis));
                results.add(item);
            }
            Map<String,Object> response = new LinkedHashMap<>();
            response.put("query", text); response.put("parsed_query", query.toString());
            response.put("total_hits", total); response.put("returned", results.size());
            response.put("matched_documents", grouped.matchedDocuments);
            response.put("duplicates_hidden", grouped.matchedDocuments - total);
            response.put("index_documents", reader.numDocs());
            response.put("created_at", Instant.now().toString()); response.put("results", results);
            response.put("ranked_with_accents", accentHint);
            String corrected = syntax ? null : ContextSpelling.correct(searcher, text, analysis, domain, "all");
            response.put("suggestion", corrected != null ? corrected : accentHint);
            writeJson(output, response);
            Path csvPath = output.resolveSibling(output.getFileName().toString().replaceFirst("(?i)\\.json$", "") + ".csv");
            try (BufferedWriter out = Files.newBufferedWriter(csvPath, StandardCharsets.UTF_8)) {
                out.write("\ufeffrank,score,title,url,domain,published_at,snippet\n");
                for (Map<String,Object> item : results) {
                    List<String> cells = new ArrayList<>();
                    for (String field : Arrays.asList("rank", "score", "title", "url", "domain", "published_at", "snippet"))
                        cells.add(csvCell(String.valueOf(item.get(field))));
                    out.write(String.join(",", cells)); out.newLine();
                }
            }
            System.out.println(JSON.writeValueAsString(response));
        }
    }
    public static void main(String[] args) throws Exception {
        System.setOut(new PrintStream(System.out, true, "UTF-8"));
        if (args.length == 2 && args[0].equals("--args-file"))
            args = JSON.readValue(Paths.get(args[1]).toFile(), String[].class);
        if (args.length == 0) throw new IllegalArgumentException("Use index, search or stats");
        Map<String,String> opts = options(args);
        switch (args[0]) {
            case "index": build(opts); break;
            case "search": search(opts); break;
            case "serve": SearchServer.serve(opts); break;
            case "stats":
                try (Directory directory = FSDirectory.open(Paths.get(opts.getOrDefault("--index", DEFAULT_INDEX)));
                     DirectoryReader reader = DirectoryReader.open(directory)) {
                    Map<String,Object> report = JSON.readValue(reader.getIndexCommit().getUserData().get("report"), LinkedHashMap.class);
                    report.putAll(indexStats(directory));
                    if (opts.containsKey("--output")) writeJson(Paths.get(opts.get("--output")), report);
                    System.out.println(JSON.writeValueAsString(report));
                }
                break;
            default: throw new IllegalArgumentException("Unknown command: " + args[0]);
        }
    }
}
