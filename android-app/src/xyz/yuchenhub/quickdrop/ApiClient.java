package xyz.yuchenhub.quickdrop;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Build;

import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;

public final class ApiClient {
    private static final String PREFS = "quickdrop_prefs";
    private static final String KEY_SERVER = "server_url";
    private static final String KEY_TOKEN = "device_token";
    private static final String KEY_DEVICE = "device_json";

    public interface ProgressListener {
        void onProgress(long doneBytes, long totalBytes);
    }

    public static final class UpdateInfo {
        public boolean available;
        public int versionCode;
        public String versionName;
        public String notes;
        public String sha256;
        public long apkSize;
    }

    private ApiClient() {}

    public static String getServerUrl(Context ctx) {
        SharedPreferences sp = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        String saved = sp.getString(KEY_SERVER, "");
        String base = (saved != null && !saved.trim().isEmpty()) ? saved.trim() : Config.DEFAULT_SERVER_URL;
        if (!base.endsWith("/")) base += "/";
        return base;
    }

    public static String getSavedToken(Context ctx) {
        return ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(KEY_TOKEN, "");
    }

    public static String getSavedDeviceJson(Context ctx) {
        return ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(KEY_DEVICE, "");
    }

    public static void saveDeviceAuth(Context ctx, String token, String deviceJson) {
        if (token == null || token.trim().isEmpty()) return;
        ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit()
            .putString(KEY_TOKEN, token.trim())
            .putString(KEY_DEVICE, deviceJson == null ? "" : deviceJson)
            .apply();
    }

    public static void clearToken(Context ctx) {
        ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit()
            .remove(KEY_TOKEN)
            .remove(KEY_DEVICE)
            .apply();
    }

    public static String ensureToken(Context ctx) throws Exception {
        String existing = getSavedToken(ctx);
        if (existing != null && !existing.isEmpty()) {
            return existing;
        }
        String model = (Build.MODEL != null && !Build.MODEL.trim().isEmpty())
            ? Build.MODEL.trim() : "Android 手机";
        JSONObject req = new JSONObject();
        req.put("device_name", model);
        req.put("role", "android");

        JSONObject resp = postJson(getServerUrl(ctx) + "api/auto-join", null, req);
        String token = resp.getString("token");
        String deviceJson = resp.optJSONObject("device") != null
            ? resp.getJSONObject("device").toString() : "";
        saveDeviceAuth(ctx, token, deviceJson);
        return token;
    }

    public static void sendText(Context ctx, String text) throws Exception {
        String token = ensureToken(ctx);
        JSONObject body = new JSONObject();
        body.put("content", text);
        try {
            postJson(getServerUrl(ctx) + "api/items/text", token, body);
        } catch (UnauthorizedException e) {
            clearToken(ctx);
            token = ensureToken(ctx);
            postJson(getServerUrl(ctx) + "api/items/text", token, body);
        }
    }

    public static void uploadStream(
        Context ctx,
        String filename,
        String mimeType,
        long totalSize,
        InputStream inputStream,
        ProgressListener listener
    ) throws Exception {
        if (totalSize <= 0) {
            throw new IOException("不支持发送空文件 (0 B)");
        }
        String token = ensureToken(ctx);
        String base = getServerUrl(ctx);

        JSONObject initBody = new JSONObject();
        initBody.put("filename", filename);
        initBody.put("size", totalSize);
        initBody.put("mime_type", (mimeType == null || mimeType.isEmpty()) ? "application/octet-stream" : mimeType);
        initBody.put("chunk_size", Config.MOBILE_CHUNK_BYTES);

        JSONObject initResp;
        try {
            initResp = postJson(base + "api/uploads/init", token, initBody);
        } catch (UnauthorizedException e) {
            clearToken(ctx);
            token = ensureToken(ctx);
            initResp = postJson(base + "api/uploads/init", token, initBody);
        }

        String uploadId = initResp.getString("upload_id");
        int chunkSize = initResp.getInt("chunk_size");
        int totalChunks = initResp.getInt("total_chunks");

        byte[] chunkBuf = new byte[chunkSize];
        long uploaded = 0;

        try {
            for (int i = 0; i < totalChunks; i++) {
                int expected = (int) Math.min(chunkSize, totalSize - uploaded);
                int filled = readFully(inputStream, chunkBuf, expected);
                if (filled != expected) {
                    throw new IOException("读取本地文件提前结束 (" + filled + "/" + expected + ")");
                }

                Exception lastErr = null;
                boolean ok = false;
                for (int attempt = 1; attempt <= 3; attempt++) {
                    try {
                        putChunk(base + "api/uploads/" + uploadId + "/chunk/" + i, token, chunkBuf, expected);
                        ok = true;
                        break;
                    } catch (Exception ex) {
                        lastErr = ex;
                        if (attempt < 3) {
                            Thread.sleep(attempt * 1200L);
                        }
                    }
                }
                if (!ok) {
                    throw lastErr != null ? lastErr : new IOException("分片上传失败");
                }
                uploaded += expected;
                if (listener != null) {
                    listener.onProgress(uploaded, totalSize);
                }
            }
            postJson(base + "api/uploads/" + uploadId + "/complete", token, new JSONObject());
        } catch (Exception ex) {
            deleteQuietly(base + "api/uploads/" + uploadId, token);
            throw ex;
        }
    }

    public static UpdateInfo checkLatestApk(Context ctx) throws Exception {
        String url = getServerUrl(ctx) + "api/app/latest";
        HttpURLConnection conn = openConn(url, "GET", null, 10000, 15000);
        try {
            int code = conn.getResponseCode();
            if (code != 200) {
                throw new IOException("HTTP " + code);
            }
            JSONObject obj = new JSONObject(readStreamString(conn.getInputStream()));
            UpdateInfo info = new UpdateInfo();
            info.available = obj.optBoolean("available", false);
            info.versionCode = obj.optInt("version_code", 0);
            info.versionName = obj.optString("version_name", "0.0.0");
            info.notes = obj.optString("notes", "");
            info.sha256 = obj.optString("sha256", "");
            info.apkSize = obj.optLong("apk_size", 0);
            return info;
        } finally {
            conn.disconnect();
        }
    }

    public static void downloadUpdateApk(
        Context ctx,
        File destFile,
        String expectedSha256,
        ProgressListener listener
    ) throws Exception {
        File parent = destFile.getParentFile();
        if (parent != null && !parent.exists()) {
            parent.mkdirs();
        }
        String url = getServerUrl(ctx) + "api/app/download";
        HttpURLConnection conn = openConn(url, "GET", null, 15000, 60000);
        try {
            int code = conn.getResponseCode();
            if (code != 200) {
                throw new IOException("下载更新包失败 (HTTP " + code + ")");
            }
            long total = conn.getContentLengthLong();
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            byte[] buf = new byte[32 * 1024];
            long done = 0;

            try (InputStream in = new BufferedInputStream(conn.getInputStream());
                 FileOutputStream out = new FileOutputStream(destFile)) {
                int n;
                while ((n = in.read(buf)) != -1) {
                    out.write(buf, 0, n);
                    md.update(buf, 0, n);
                    done += n;
                    if (listener != null) {
                        listener.onProgress(done, total > 0 ? total : done);
                    }
                }
            }

            if (expectedSha256 != null && !expectedSha256.trim().isEmpty()) {
                String actual = toHex(md.digest());
                if (!actual.equalsIgnoreCase(expectedSha256.trim())) {
                    destFile.delete();
                    throw new IOException("安装包完整性校验失败 (SHA256 不匹配)");
                }
            }
        } finally {
            conn.disconnect();
        }
    }

    private static JSONObject postJson(String url, String token, JSONObject body) throws Exception {
        byte[] bytes = body.toString().getBytes(StandardCharsets.UTF_8);
        HttpURLConnection conn = openConn(url, "POST", token, 15000, 30000);
        conn.setDoOutput(true);
        conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
        conn.setFixedLengthStreamingMode(bytes.length);
        try {
            try (OutputStream os = conn.getOutputStream()) {
                os.write(bytes);
            }
            int code = conn.getResponseCode();
            if (code == 401) {
                throw new UnauthorizedException();
            }
            InputStream stream = (code >= 200 && code < 300) ? conn.getInputStream() : conn.getErrorStream();
            String respText = stream != null ? readStreamString(stream) : "";
            if (code < 200 || code >= 300) {
                String detail = respText;
                try {
                    detail = new JSONObject(respText).optString("detail", respText);
                } catch (Exception ignored) {}
                throw new IOException("请求失败 (" + code + "): " + detail);
            }
            return respText.isEmpty() ? new JSONObject() : new JSONObject(respText);
        } finally {
            conn.disconnect();
        }
    }

    private static void putChunk(String url, String token, byte[] data, int len) throws Exception {
        HttpURLConnection conn = openConn(url, "PUT", token, 15000, 60000);
        conn.setDoOutput(true);
        conn.setRequestProperty("Content-Type", "application/octet-stream");
        conn.setFixedLengthStreamingMode(len);
        try {
            try (OutputStream os = conn.getOutputStream()) {
                os.write(data, 0, len);
            }
            int code = conn.getResponseCode();
            if (code < 200 || code >= 300) {
                InputStream err = conn.getErrorStream();
                String msg = err != null ? readStreamString(err) : "";
                throw new IOException("分片写入失败 (" + code + "): " + msg);
            }
        } finally {
            conn.disconnect();
        }
    }

    private static void deleteQuietly(String url, String token) {
        try {
            HttpURLConnection conn = openConn(url, "DELETE", token, 5000, 5000);
            conn.getResponseCode();
            conn.disconnect();
        } catch (Exception ignored) {}
    }

    private static HttpURLConnection openConn(String urlStr, String method, String token, int connMs, int readMs) throws IOException {
        HttpURLConnection conn = (HttpURLConnection) new URL(urlStr).openConnection();
        conn.setRequestMethod(method);
        conn.setConnectTimeout(connMs);
        conn.setReadTimeout(readMs);
        conn.setRequestProperty("User-Agent", "QuickDropAndroid/" + Config.VERSION_NAME);
        if (token != null && !token.isEmpty()) {
            conn.setRequestProperty("Authorization", "Bearer " + token);
        }
        return conn;
    }

    private static int readFully(InputStream in, byte[] buf, int target) throws IOException {
        int offset = 0;
        while (offset < target) {
            int n = in.read(buf, offset, target - offset);
            if (n == -1) break;
            offset += n;
        }
        return offset;
    }

    private static String readStreamString(InputStream in) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buf = new byte[8192];
        int n;
        while ((n = in.read(buf)) != -1) {
            out.write(buf, 0, n);
        }
        return out.toString("UTF-8");
    }

    private static String toHex(byte[] bytes) {
        StringBuilder sb = new StringBuilder(bytes.length * 2);
        for (byte b : bytes) {
            sb.append(String.format("%02x", b & 0xff));
        }
        return sb.toString();
    }

    private static final class UnauthorizedException extends IOException {}
}
