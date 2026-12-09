import java.lang.reflect.*;
import java.nio.file.Paths;

/** Optional VnCoreNLP adapter; the CLI remains usable without downloaded models. */
final class VietnameseSegmenter {
    private final Object pipeline;
    private final Constructor<?> annotation;
    private final Method annotate, words, form;

    VietnameseSegmenter() throws Exception {
        Class<?> type = Class.forName("vn.pipeline.VnCoreNLP");
        // Upstream 1.2 uses URL.getPath() without decoding escaped spaces/Unicode.
        // Set its public model directory to the actual filesystem path first.
        Class.forName("vn.pipeline.Utils").getField("jarDir").set(null,
            Paths.get(type.getProtectionDomain().getCodeSource().getLocation().toURI()).getParent().toString());
        Class<?> annotationType = Class.forName("vn.pipeline.Annotation");
        pipeline = type.getConstructor(String[].class).newInstance((Object) new String[]{"wseg"});
        annotation = annotationType.getConstructor(String.class);
        annotate = type.getMethod("annotate", annotationType);
        words = annotationType.getMethod("getWords");
        form = Class.forName("vn.pipeline.Word").getMethod("getForm");
    }

    // VnCoreNLP reuses mutable tokenizer state. Serialize calls across HTTP workers.
    synchronized String segment(String text) throws Exception {
        if (text.isBlank()) return "";
        text = HustSearch.nfc(text);
        StringBuilder out = new StringBuilder();
        // Bound upstream annotation memory for long PDF/Office documents.
        // Prefer sentence boundaries, then whitespace; never split a UTF-16 pair.
        int start = 0;
        while (start < text.length()) {
            int end = Math.min(text.length(), start + 8000);
            if (end < text.length()) {
                int boundary = text.lastIndexOf(". ", end);
                if (boundary < start + 4000) boundary = text.lastIndexOf(' ', end);
                if (boundary > start) end = boundary + 1;
                else if (Character.isHighSurrogate(text.charAt(end - 1))) end--;
            }
            Object value = annotation.newInstance(text.substring(start, end));
            annotate.invoke(pipeline, value);
            // VnCoreNLP 1.2's getWordSegmentedText() returns CoNLL columns in
            // its distributed JAR. Read actual word forms, never tags/indices.
            for (Object word : (Iterable<?>) words.invoke(value)) {
                String token = (String) form.invoke(word);
                if (token.codePoints().anyMatch(Character::isLetterOrDigit)) out.append(token).append(' ');
            }
            start = end;
        }
        return out.toString().trim();
    }
}
