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
    static final Pattern NON_WORD = Pattern.compile("[^\\p{L}\\p{N}]+");
    // Hypothesis 2: anchor text describes the destination page (field boost).
    static final float TITLE_BOOST = 3f, ANCHOR_BOOST = 2f, CONTENT_BOOST = 1f;
    // Extra score when accented query words occur with the same accents (CHỜ XÁC NHẬN).
    static final float EXACT_ACCENT_BOOST = Float.parseFloat(System.getProperty("hust.accentBoost", "4"));
    static final String[] EXACT_FIELDS = {"title_exact", "anchor_exact", "content_exact"};
    static final float[] EXACT_BOOSTS = {TITLE_BOOST, ANCHOR_BOOST, CONTENT_BOOST};
    // Hypothesis 1: editorial in-links (menus/footers excluded) are votes for the page.
    // Saturation adds at most INLINK_WEIGHT; half of it at INLINK_PIVOT citing pages.
    static final String FEATURES = "features", INLINKS = "inlinks";
    static final float INLINK_WEIGHT = 1.5f, INLINK_PIVOT = 5f;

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
        Analyzer syllables = new Analyzer() {
            protected TokenStreamComponents createComponents(String field) {
                StandardTokenizer tokenizer = new StandardTokenizer();
                TokenStream stream = new LowerCaseFilter(tokenizer);
                stream = new ASCIIFoldingFilter(stream);
                return new TokenStreamComponents(tokenizer, stream);
            }
        };
        Analyzer words = new Analyzer() {
            protected TokenStreamComponents createComponents(String field) {
                WhitespaceTokenizer tokenizer = new WhitespaceTokenizer();
                return new TokenStreamComponents(tokenizer,
                    new ASCIIFoldingFilter(new LowerCaseFilter(tokenizer)));
            }
        };
        // Accent-preserving copy: lower case only, so "hỏng" and "hồng" stay different.
        Analyzer exact = new Analyzer() {
            protected TokenStreamComponents createComponents(String field) {
                StandardTokenizer tokenizer = new StandardTokenizer();
                return new TokenStreamComponents(tokenizer, new LowerCaseFilter(tokenizer));
            }
        };
        return new PerFieldAnalyzerWrapper(syllables, Map.of("title_words", words, "content_words", words,
            "anchor_words", words, "title_exact", exact, "anchor_exact", exact, "content_exact", exact));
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
        if (args[0].equals("index")) allowed.addAll(Arrays.asList("--input", "--segmentation", "--anchors"));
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

    /** Validated fields of one input record; reason 3 = invalid/out of scope, 4 = blank. */
    static final class Prepared {
        String url, host, content = "", anchorText = ""; URI uri; int reason;
    }

    static Prepared prepare(JsonNode r, Map<String,JsonNode> anchors) {
        Prepared p = new Prepared();
        p.url = value(r, "final_url");
        if (p.url.isEmpty()) p.url = value(r, "url");
        // Legacy HUST links contain spaces and backslashes in paths.
        // Escape these for validation, retaining the original source URL.
        try { p.uri = URI.create(p.url.replace("\\", "%5C").replace(" ", "%20")); }
        catch (IllegalArgumentException exc) { p.reason = 3; return p; }
        String host = p.uri.getHost(), scheme = p.uri.getScheme();
        if (host == null || p.uri.getUserInfo() != null ||
            !("https".equalsIgnoreCase(scheme) || "http".equalsIgnoreCase(scheme))) { p.reason = 3; return p; }
        p.host = host.toLowerCase(Locale.ROOT);
        if (!(p.host.equals("hust.edu.vn") || p.host.endsWith(".hust.edu.vn"))) { p.reason = 3; return p; }
        p.content = nfc(value(r, "content"));
        // desc: description text collected from links pointing here (extract-new).
        JsonNode links = anchors.get(p.url);
        p.anchorText = nfc(value(r, "desc"));
        if (p.anchorText.isEmpty() && links != null) p.anchorText = nfc(value(links, "anchor_text"));
        // Pages known only from links (never extracted) are searchable by desc.
        if (p.content.isEmpty() && p.anchorText.isEmpty()) p.reason = 4;
        return p;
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
        // Output of: python -m hust_collect anchors (one line per destination URL).
        Map<String,JsonNode> anchors = new HashMap<>();
        Path anchorsPath = opts.containsKey("--anchors") ? Paths.get(opts.get("--anchors")) : null;
        if (anchorsPath != null) {
            if (!Files.isRegularFile(anchorsPath)) throw new FileNotFoundException(anchorsPath.toString());
            records(anchorsPath, r -> anchors.put(value(r, "url"), r));
        }
        long[] withAnchors = new long[3]; // with anchor text/desc, with editorial in-links, desc only
        Map<String,Object> report = new LinkedHashMap<>();
        long[] counts = new long[7]; // read, indexed, duplicate URL, invalid, blank, limited word boost, URL variant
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
                // First pass: pick one record per canonical URL and find near-duplicates (Dedup.java).
                Dedup dedup = new Dedup();
                records(input, r -> {
                    Prepared p = prepare(r, anchors);
                    if (p.uri != null && p.reason == 0) dedup.observe(p.uri, p.url, nfc(value(r, "title")), p.content);
                });
                dedup.finish();
                records(input, r -> {
                    counts[0]++;
                    Prepared p = prepare(r, anchors);
                    if (p.reason == 3) { counts[3]++; return; }
                    if (p.reason == 4) { counts[4]++; return; }
                    String url = p.url, host = p.host, content = p.content, anchorText = p.anchorText;
                    URI uri = p.uri;
                    JsonNode links = anchors.get(url);
                    if (!urls.add(url)) { counts[2]++; return; }
                    // Another variant of the same page (http/https, trailing "/", ...) is kept instead.
                    if (!dedup.keep(url)) { counts[6]++; return; }
                    if (content.isEmpty()) withAnchors[2]++;
                    String title = nfc(value(r, "title"));
                    String id = hash(url);
                    Document document = new Document();
                    document.add(new StringField("id", id, Field.Store.YES));
                    document.add(new StringField("url", url, Field.Store.YES));
                    document.add(new StringField("domain", host, Field.Store.YES));
                    document.add(new TextField("title", title, Field.Store.YES));
                    document.add(new TextField("content", content, Field.Store.YES));
                    document.add(new TextField("title_exact", title, Field.Store.NO));
                    document.add(new TextField("content_exact", content, Field.Store.NO));
                    // Pages known only from links have no content: never group them with each other.
                    String duplicateKey = content.isEmpty() ? hash("url-only\n" + url) : dedup.groupKey(duplicateKey(content));
                    document.add(new StringField("duplicate_key", duplicateKey, Field.Store.YES));
                    document.add(new SortedDocValuesField("duplicate_key", new BytesRef(duplicateKey)));
                    document.add(new NumericDocValuesField("source_quality", sourceQuality(uri, url)));
                    searchGroups.add(duplicateKey);
                    long inlinks = links == null ? 0 : links.path("inlinks_editorial_pages").asLong(0);
                    if (r.path("blink").isArray()) {
                        // Editorial backlinks: distinct source pages outside menus/footers.
                        Set<String> sources = new HashSet<>();
                        for (JsonNode b : r.path("blink"))
                            if (!b.path("template").asBoolean(false)) sources.add(value(b, "src"));
                        inlinks = sources.size();
                    }
                    if (!anchorText.isEmpty()) {
                        document.add(new TextField("anchor", anchorText, Field.Store.YES));
                        document.add(new TextField("anchor_exact", anchorText, Field.Store.NO));
                        withAnchors[0]++;
                    }
                    if (inlinks > 0) {
                        document.add(new FeatureField(FEATURES, INLINKS, inlinks));
                        withAnchors[1]++;
                    }
                    document.add(new StoredField("inlinks", inlinks));
                    if (segmenter != null) {
                        int end = Math.min(content.length(), WORD_BOOST_CHARS);
                        if (end < content.length()) {
                            counts[5]++;
                            if (Character.isHighSurrogate(content.charAt(end - 1))) end--;
                        }
                        Path cache = output.resolve("nlp-cache");
                        document.add(new TextField("title_words", segmentedCached(title, cache), Field.Store.NO));
                        document.add(new TextField("content_words", segmentedCached(content.substring(0, end), cache), Field.Store.NO));
                        if (!anchorText.isEmpty())
                            document.add(new TextField("anchor_words", segmentedCached(anchorText, cache), Field.Store.NO));
                    }
                    String published = value(r, "published_at");
                    document.add(new StoredField("published_at", published));
                    String fileType = value(r, "file_type").toLowerCase(Locale.ROOT);
                    if (fileType.isEmpty()) fileType = uri.getPath() != null && uri.getPath().toLowerCase(Locale.ROOT).endsWith(".pdf") ? "pdf" : "html";
                    document.add(new StringField("file_type", fileType, Field.Store.YES));
                    writer.addDocument(document);
                    contentHashes.add(hash(content));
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
                report.put("url_variants_skipped", counts[6]);
                report.put("url_normalization", "ignore http/https, www., trailing /, index.php|html, default port, utm_*/session params, param order");
                report.put("near_duplicate_pairs", dedup.nearDuplicatePairs);
                report.put("near_duplicate_groups", dedup.nearDuplicateGroups);
                report.put("near_duplicate_rule", "same normalized title and Jaccard(3-syllable shingles, bottom-" + Dedup.SKETCH + " MinHash) >= " + Dedup.MIN_JACCARD + "; titles shared by > " + Dedup.MAX_TITLE_GROUP + " pages skipped");
                report.put("invalid_or_out_of_scope_skipped", counts[3]);
                report.put("blank_content_skipped", counts[4]);
                report.put("unique_contents", contentHashes.size());
                report.put("content_duplicates_retained", counts[1] - contentHashes.size());
                report.put("unique_search_results", searchGroups.size());
                report.put("search_duplicates_grouped", counts[1] - searchGroups.size());
                report.put("result_deduplication", "normalized full content; collapse after filters, before pagination/export");
                report.put("domains", hosts);
                report.put("analyzer", "NFC -> StandardTokenizer -> LowerCaseFilter -> ASCIIFoldingFilter");
                report.put("word_segmentation", segmenter == null ? "not_applied; Vietnamese syllable/token analysis" : "vncorenlp; syllable fields with segmented-word ranking boost");
                report.put("schema_version", 5);
                report.put("accent_ranking", "title_exact/anchor_exact/content_exact: lower case, accents kept; boost " + EXACT_ACCENT_BOOST);
                report.put("anchors", anchorsPath == null ? "not_used" : anchorsPath.toAbsolutePath().toString());
                report.put("documents_with_anchor_text", withAnchors[0]);
                report.put("documents_with_editorial_inlinks", withAnchors[1]);
                report.put("documents_desc_only", withAnchors[2]);
                report.put("segmented_boost_max_chars", WORD_BOOST_CHARS);
                report.put("documents_with_limited_word_boost", counts[5]);
                report.put("segmented_analyzer", segmenter == null ? "not_applied" : "VnCoreNLP wseg -> WhitespaceTokenizer -> LowerCaseFilter -> ASCIIFoldingFilter");
                report.put("ranking", "BM25; title boost " + TITLE_BOOST + ", anchor boost " + ANCHOR_BOOST
                    + ", content boost " + CONTENT_BOOST + "; in-link saturation weight " + INLINK_WEIGHT
                    + " pivot " + INLINK_PIVOT + (segmenter == null ? "" : "; segmented query boost 0.4"));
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
            for (String name : Arrays.asList("title", "anchor", "content", "title_words", "anchor_words", "content_words",
                    "title_exact", "anchor_exact", "content_exact")) {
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
            for (String field : Arrays.asList("title", "anchor", "content", "title_words", "anchor_words", "content_words",
                    "title_exact", "anchor_exact", "content_exact")) {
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
    static String bodyOrDesc(Document d) {
        String content = Optional.ofNullable(d.get("content")).orElse("");
        return content.isEmpty() ? Optional.ofNullable(d.get("anchor")).orElse("") : content;
    }
    static String snippet(String content, String query, Analyzer analysis) throws Exception {
        ParsedQuery parsed = new ParsedQuery(query);
        List<List<String>> phrases = new ArrayList<>();
        for (String phrase : parsed.phrases) phrases.add(terms(analysis, "content", phrase));
        Set<String> tokens = new HashSet<>(terms(analysis, "content", query.replace("\"", " ")));
        // Prefer the first exact occurrence of a "..." phrase, else the first matching word.
        int offset = -1, fallback = -1;
        List<String> window = new ArrayList<>(); List<Integer> starts = new ArrayList<>();
        int longest = phrases.stream().mapToInt(List::size).max().orElse(0);
        try (TokenStream stream = analysis.tokenStream("content", content)) {
            org.apache.lucene.analysis.tokenattributes.CharTermAttribute term =
                stream.addAttribute(org.apache.lucene.analysis.tokenattributes.CharTermAttribute.class);
            org.apache.lucene.analysis.tokenattributes.OffsetAttribute position =
                stream.addAttribute(org.apache.lucene.analysis.tokenattributes.OffsetAttribute.class);
            stream.reset();
            while (stream.incrementToken()) {
                String t = term.toString();
                if (fallback < 0 && tokens.contains(t)) { fallback = position.startOffset(); if (longest == 0) break; }
                if (longest == 0) continue;
                window.add(t); starts.add(position.startOffset());
                if (window.size() > longest) { window.remove(0); starts.remove(0); }
                for (List<String> p : phrases) {
                    int n = p.size();
                    if (n > 0 && window.size() >= n && window.subList(window.size() - n, window.size()).equals(p)) {
                        offset = starts.get(window.size() - n); break;
                    }
                }
                if (offset >= 0) break;
            }
            stream.end();
        }
        if (offset < 0) offset = Math.max(fallback, 0);
        offset = Math.max(0, offset - 90);
        // Start at a word boundary so the excerpt does not begin mid-syllable.
        while (offset > 0 && Character.isLetterOrDigit(content.charAt(offset - 1)) && offset > 0) offset--;
        int end = Math.min(content.length(), offset + 360);
        while (end < content.length() && Character.isLetterOrDigit(content.charAt(end)) && end < offset + 400) end++;
        return (offset > 0 ? "…" : "") + content.substring(offset, end).replaceAll("\\s+", " ").strip()
            + (end < content.length() ? "…" : "");
    }
    // Quote marks typed on Vietnamese/macOS keyboards are often “smart” quotes.
    static final Pattern QUOTES = Pattern.compile("[“”„‟″«»＂]");
    static final Pattern PHRASE = Pattern.compile("\"([^\"]*)(?:\"|$)");

    /** Search-box syntax: text inside "..." must occur as an exact phrase; the rest is free text. */
    static final class ParsedQuery {
        final List<String> phrases = new ArrayList<>();
        final String free;
        ParsedQuery(String text) {
            Matcher m = PHRASE.matcher(QUOTES.matcher(nfc(text)).replaceAll("\""));
            StringBuilder rest = new StringBuilder();
            while (m.find()) {
                String phrase = m.group(1).strip();
                if (!phrase.isEmpty()) phrases.add(phrase);
                m.appendReplacement(rest, " ");
            }
            m.appendTail(rest);
            free = rest.toString().replace("\"", " ").strip();
        }
    }

    static List<String> terms(Analyzer analysis, String field, String text) throws IOException {
        List<String> out = new ArrayList<>();
        try (TokenStream stream = analysis.tokenStream(field, nfc(text))) {
            org.apache.lucene.analysis.tokenattributes.CharTermAttribute term =
                stream.addAttribute(org.apache.lucene.analysis.tokenattributes.CharTermAttribute.class);
            stream.reset(); while (stream.incrementToken()) out.add(term.toString()); stream.end();
        }
        return out;
    }

    static Query query(String text, Analyzer analysis, boolean syntax, String mode) throws Exception {
        return query(text, analysis, syntax, mode, true);
    }

    static boolean accented(String word) {
        return !Normalizer.normalize(word, Normalizer.Form.NFD).replaceAll("\\p{M}+", "").replace('đ', 'd').equals(word);
    }

    /** Ranking-only clause on the accent-preserving fields; null when the query has no accents. */
    static Query accentQuery(ParsedQuery parsed, Analyzer analysis) throws IOException {
        BooleanQuery.Builder out = new BooleanQuery.Builder();
        int clauses = 0;
        for (String phrase : parsed.phrases) {
            List<String> words = terms(analysis, "content_exact", phrase);
            if (words.isEmpty() || words.stream().noneMatch(HustSearch::accented)) continue;
            for (int f = 0; f < EXACT_FIELDS.length; f++) {
                PhraseQuery.Builder pq = new PhraseQuery.Builder();
                for (String w : words) pq.add(new Term(EXACT_FIELDS[f], w));
                out.add(new BoostQuery(pq.build(), EXACT_BOOSTS[f]), BooleanClause.Occur.SHOULD); clauses++;
            }
        }
        // Free-text words, all of them (so "thi" keeps its weight next to "lịch"), but only when
        // the user typed accents: an unaccented query keeps the accent-insensitive ranking.
        List<String> free = terms(analysis, "content_exact", parsed.free);
        if (free.stream().noneMatch(HustSearch::accented)) free = List.of();
        for (String w : new LinkedHashSet<>(free)) {
            for (int f = 0; f < EXACT_FIELDS.length; f++) {
                out.add(new BoostQuery(new TermQuery(new Term(EXACT_FIELDS[f], w)), EXACT_BOOSTS[f]), BooleanClause.Occur.SHOULD);
                clauses++;
            }
        }
        return clauses == 0 ? null : out.build();
    }

    /** ranking=false returns only the matching part (used to count hits for spelling suggestions). */
    static Query query(String text, Analyzer analysis, boolean syntax, String mode, boolean ranking) throws Exception {
        return query(text, analysis, syntax, mode, ranking, null, null);
    }

    /**
     * Free text where a word or word sequence belongs to a synonym group: that part matches
     * (what was typed) OR (each alternative as a phrase, score x Synonyms.BOOST). Text inside
     * "..." is never expanded. Expansions used are added to {@code used} (may be null).
     */
    static Query freeQuery(String free, Analyzer analysis, MultiFieldQueryParser parser, String mode,
                           Synonyms synonyms, List<Map<String,Object>> used) throws Exception {
        List<String> tokens = terms(analysis, "content", free);
        List<Synonyms.Match> matches = synonyms == null ? List.of() : synonyms.find(tokens);
        if (matches.isEmpty()) return parser.parse(QueryParser.escape(free));
        // Written words of the query, for display, when they line up with the analysed tokens.
        List<String> written = new ArrayList<>();
        Matcher w = SpellSuggester.WORD.matcher(nfc(free));
        while (w.find()) written.add(w.group());
        if (written.size() != tokens.size()) written = null;
        BooleanClause.Occur occur = mode.equals("any") ? BooleanClause.Occur.SHOULD : BooleanClause.Occur.MUST;
        BooleanQuery.Builder out = new BooleanQuery.Builder();
        int next = 0;
        for (Synonyms.Match m : matches) {
            for (; next < m.start; next++) out.add(parser.parse(QueryParser.escape(tokens.get(next))), occur);
            BooleanQuery.Builder typed = new BooleanQuery.Builder();
            for (int i = m.start; i < m.end; i++) typed.add(parser.parse(QueryParser.escape(tokens.get(i))), BooleanClause.Occur.MUST);
            BooleanQuery.Builder unit = new BooleanQuery.Builder().add(typed.build(), BooleanClause.Occur.SHOULD);
            // The typed words form a known term ("ky tuc xa"): adjacent occurrences rank higher.
            if (m.end - m.start > 1)
                unit.add(parser.parse("\"" + QueryParser.escape(String.join(" ", tokens.subList(m.start, m.end))) + "\""), BooleanClause.Occur.SHOULD);
            List<String> to = new ArrayList<>();
            for (List<String> alt : m.alternatives) {
                String joined = String.join(" ", alt);
                Query q = parser.parse(alt.size() == 1 ? QueryParser.escape(joined) : "\"" + QueryParser.escape(joined) + "\"");
                // Not scaled by phrase length: tried, it ranked stray "ktx" pages above "ký túc xá" ones
                // (MAP@10 on lucene-search/eval_queries.json 0.865 -> 0.838).
                unit.add(new BoostQuery(q, Synonyms.BOOST), BooleanClause.Occur.SHOULD);
                to.add(synonyms.written(alt));
            }
            out.add(unit.build(), occur);
            next = m.end;
            if (used != null) {
                Map<String,Object> item = new LinkedHashMap<>();
                item.put("from", written == null ? synonyms.written(tokens.subList(m.start, m.end))
                    : String.join(" ", written.subList(m.start, m.end)));
                item.put("to", to);
                used.add(item);
            }
        }
        for (; next < tokens.size(); next++) out.add(parser.parse(QueryParser.escape(tokens.get(next))), occur);
        return out.build();
    }

    static Query query(String text, Analyzer analysis, boolean syntax, String mode, boolean ranking,
                       Synonyms synonyms, List<Map<String,Object>> used) throws Exception {
        MultiFieldQueryParser parser = new MultiFieldQueryParser(new String[]{"title", "anchor", "content"},
            analysis, Map.of("title", TITLE_BOOST, "anchor", ANCHOR_BOOST, "content", CONTENT_BOOST));
        parser.setDefaultOperator(mode.equals("any") ? QueryParser.Operator.OR : QueryParser.Operator.AND);
        BooleanQuery.Builder matching = new BooleanQuery.Builder();
        String free = "";
        if (syntax) {
            matching.add(parser.parse(nfc(text)), BooleanClause.Occur.MUST);
        } else {
            ParsedQuery parsed = new ParsedQuery(text);
            List<String> phrases = new ArrayList<>(parsed.phrases);
            free = parsed.free;
            if (mode.equals("phrase") && !free.isEmpty()) { phrases.add(free); free = ""; }
            // Each "..." is an exact phrase (same order, adjacent syllables) in title, desc or content.
            for (String phrase : phrases)
                if (!terms(analysis, "content", phrase).isEmpty())
                    matching.add(parser.parse("\"" + QueryParser.escape(phrase) + "\""), BooleanClause.Occur.MUST);
            if (terms(analysis, "content", free).isEmpty()) free = "";
            if (!free.isEmpty())
                matching.add(freeQuery(free, analysis, parser, mode, synonyms, used), BooleanClause.Occur.MUST);
        }
        BooleanQuery base = matching.build();
        if (base.clauses().isEmpty()) throw new IllegalArgumentException("Truy vấn chưa có từ khóa hợp lệ.");
        if (!ranking) return base;
        // In-links only reorder matches; they never make a page match on their own.
        BooleanQuery.Builder ranked = new BooleanQuery.Builder().add(base, BooleanClause.Occur.MUST)
            .add(FeatureField.newSaturationQuery(FEATURES, INLINKS, INLINK_WEIGHT, INLINK_PIVOT), BooleanClause.Occur.SHOULD);
        // Accents only reorder: pages using the same accents as the query rank higher.
        Query accents = syntax ? null : accentQuery(new ParsedQuery(text), analysis);
        if (accents != null) ranked.add(new BoostQuery(accents, EXACT_ACCENT_BOOST), BooleanClause.Occur.SHOULD);
        // Keep the syllable query mandatory: unaccented queries must still match,
        // even when segmentation differs from the accented source document.
        // The segmented-word boost applies to the free-text part only.
        if (segmenter == null || syntax || free.isEmpty()) return ranked.build();
        MultiFieldQueryParser words = new MultiFieldQueryParser(new String[]{"title_words", "anchor_words", "content_words"},
            analysis, Map.of("title_words", TITLE_BOOST, "anchor_words", ANCHOR_BOOST, "content_words", CONTENT_BOOST));
        words.setDefaultOperator(mode.equals("any") ? QueryParser.Operator.OR : QueryParser.Operator.AND);
        String segmented = segmenter.segment(free);
        if (terms(analysis, "content_words", segmented).isEmpty()) return ranked.build();
        Query extra = words.parse(QueryParser.escape(segmented));
        return ranked.add(new BoostQuery(extra, .4f), BooleanClause.Occur.SHOULD).build();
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
            Query query = query(text, analysis, opts.containsKey("--syntax"), "all");
            if (!domain.isEmpty()) query = new BooleanQuery.Builder()
                .add(query, BooleanClause.Occur.MUST)
                .add(new TermQuery(new Term("domain", domain)), BooleanClause.Occur.FILTER).build();
            IndexSearcher searcher = new IndexSearcher(reader);
            searcher.setSimilarity(new BM25Similarity());
            DistinctResults grouped = DistinctResults.collect(searcher, query);
            int total = grouped.groups.size();
            List<Map<String,Object>> results = new ArrayList<>();
            for (DistinctResults.Group hit : grouped.groups.subList(0, Math.min(limit, total))) {
                Document d = searcher.storedFields().document(hit.doc);
                Map<String,Object> item = new LinkedHashMap<>();
                item.put("rank", results.size() + 1); item.put("score", hit.score);
                item.put("duplicate_count", hit.copies); item.put("dedup_key", hit.key);
                for (String field : Arrays.asList("id", "title", "url", "domain", "published_at", "file_type", "inlinks"))
                    item.put(field, d.get(field));
                item.put("desc", Optional.ofNullable(d.get("anchor")).orElse(""));
                item.put("snippet", snippet(bodyOrDesc(d), text, analysis));
                results.add(item);
            }
            Map<String,Object> response = new LinkedHashMap<>();
            response.put("query", text); response.put("parsed_query", query.toString());
            response.put("total_hits", total); response.put("returned", results.size());
            response.put("matched_documents", grouped.matchedDocuments);
            response.put("duplicates_hidden", grouped.matchedDocuments - total);
            response.put("index_documents", reader.numDocs());
            response.put("created_at", Instant.now().toString()); response.put("results", results);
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
