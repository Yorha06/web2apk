package com.myexample.webtoapk;

import android.content.Context;
import android.webkit.WebResourceResponse;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.Iterator;
import java.util.Locale;
import java.util.Map;
import org.json.JSONObject;

final class RedirectResources {
    private static volatile RedirectResources instance;

    private static final class Entry {
        final String file;
        final String mime;
        volatile byte[] bytes;
        Entry(String file, String mime) { this.file = file; this.mime = mime; }
    }

    private final Context appContext;
    private final Map<String, Entry> map = new HashMap<>(128);

    private RedirectResources(Context ctx) {
        this.appContext = ctx != null ? ctx.getApplicationContext() : null;
        if (this.appContext != null) loadIndex();
    }

    static RedirectResources get(Context ctx) {
        RedirectResources inst = instance;
        if (inst != null) return inst;
        synchronized (RedirectResources.class) {
            inst = instance;
            if (inst != null) return inst;
            inst = new RedirectResources(ctx);
            instance = inst;
            return inst;
        }
    }

    private void loadIndex() {
        try (InputStream is = appContext.getAssets().open("ublock/redirect-resources.json")) {
            JSONObject obj = new JSONObject(readUtf8(is));
            Map<String, Entry> dedup = new HashMap<>();
            Iterator<String> keys = obj.keys();
            while (keys.hasNext()) {
                String k = keys.next();
                JSONObject item = obj.getJSONObject(k);
                String file = item.getString("file");
                String mime = item.optString("mime", "text/plain");
                Entry e = dedup.get(file);
                if (e == null) {
                    e = new Entry(file, mime);
                    dedup.put(file, e);
                }
                map.put(k.toLowerCase(Locale.US), e);
            }
        } catch (Exception ignored) {}
    }

    WebResourceResponse responseFor(String token) {
        if (token == null || token.isEmpty() || appContext == null) return null;
        String key = token.trim().toLowerCase(Locale.US);
        int colon = key.indexOf(':');
        if (colon > 0 && !key.startsWith("abp-resource:")) {
            String tail = key.substring(colon + 1);
            if (tail.matches("-?\\d+")) key = key.substring(0, colon);
        }
        Entry e = map.get(key);
        if (e == null) return null;
        byte[] data = e.bytes;
        if (data == null) {
            synchronized (e) {
                data = e.bytes;
                if (data == null) {
                    data = loadAssetBytes("ublock/war/" + e.file);
                    e.bytes = data;
                }
            }
        }
        String enc = (e.mime.startsWith("text/") || e.mime.contains("javascript")
                || e.mime.contains("json") || e.mime.contains("xml")) ? "UTF-8" : null;
        WebResourceResponse resp = new WebResourceResponse(e.mime, enc, new ByteArrayInputStream(data));
        Map<String, String> headers = new HashMap<>();
        headers.put("Access-Control-Allow-Origin", "*");
        headers.put("Cache-Control", "max-age=86400");
        resp.setResponseHeaders(headers);
        return resp;
    }

    private byte[] loadAssetBytes(String path) {
        try (InputStream is = appContext.getAssets().open(path)) {
            ByteArrayOutputStream bos = new ByteArrayOutputStream();
            byte[] buf = new byte[4096];
            int n;
            while ((n = is.read(buf)) >= 0) bos.write(buf, 0, n);
            return bos.toByteArray();
        } catch (Exception ignored) {
            return new byte[0];
        }
    }

    private static String readUtf8(InputStream is) throws Exception {
        ByteArrayOutputStream bos = new ByteArrayOutputStream();
        byte[] buf = new byte[4096];
        int n;
        while ((n = is.read(buf)) >= 0) bos.write(buf, 0, n);
        return bos.toString(StandardCharsets.UTF_8.name());
    }
}
