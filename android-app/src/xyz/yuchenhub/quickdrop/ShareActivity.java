package xyz.yuchenhub.quickdrop;

import android.app.Activity;
import android.app.ProgressDialog;
import android.content.ContentResolver;
import android.content.Intent;
import android.database.Cursor;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.OpenableColumns;
import android.webkit.MimeTypeMap;
import android.widget.Toast;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.util.ArrayList;
import java.util.List;

public class ShareActivity extends Activity {
    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private ProgressDialog progressDialog;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        Intent intent = getIntent();
        if (intent == null) {
            finish();
            return;
        }
        String action = intent.getAction();
        String type = intent.getType();

        if (Intent.ACTION_SEND.equals(action)) {
            Uri stream = intent.getParcelableExtra(Intent.EXTRA_STREAM);
            String text = intent.getStringExtra(Intent.EXTRA_TEXT);
            if (stream != null) {
                List<Uri> single = new ArrayList<>();
                single.add(stream);
                handleFiles(single, type);
            } else if (text != null && !text.trim().isEmpty()) {
                handleText(text);
            } else {
                Toast.makeText(this, "未检测到可分享的内容", Toast.LENGTH_SHORT).show();
                finish();
            }
        } else if (Intent.ACTION_SEND_MULTIPLE.equals(action)) {
            ArrayList<Uri> streams = intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM);
            if (streams != null && !streams.isEmpty()) {
                handleFiles(streams, type);
            } else {
                Toast.makeText(this, "未检测到可分享的文件", Toast.LENGTH_SHORT).show();
                finish();
            }
        } else {
            finish();
        }
    }

    private void handleText(String text) {
        Toast.makeText(this, "正在发送到电脑…", Toast.LENGTH_SHORT).show();
        new Thread(() -> {
            try {
                ApiClient.sendText(this, text);
                mainHandler.post(() -> {
                    Toast.makeText(this, "已发送到电脑 ✓", Toast.LENGTH_SHORT).show();
                    finish();
                });
            } catch (Exception e) {
                mainHandler.post(() -> {
                    Toast.makeText(this, "发送失败：" + e.getMessage(), Toast.LENGTH_LONG).show();
                    finish();
                });
            }
        }).start();
    }

    @SuppressWarnings("deprecation")
    private void handleFiles(List<Uri> uris, String fallbackMime) {
        progressDialog = new ProgressDialog(this);
        progressDialog.setTitle("文件传输助手");
        progressDialog.setMessage("准备发送 " + uris.size() + " 个文件到电脑…");
        progressDialog.setProgressStyle(ProgressDialog.STYLE_HORIZONTAL);
        progressDialog.setMax(100);
        progressDialog.setCancelable(false);
        progressDialog.show();

        new Thread(() -> {
            int sent = 0;
            try {
                for (int idx = 0; idx < uris.size(); idx++) {
                    Uri uri = uris.get(idx);
                    int currentNum = idx + 1;
                    int totalCount = uris.size();
                    uploadSingleUri(uri, fallbackMime, currentNum, totalCount);
                    sent++;
                }
                final int count = sent;
                mainHandler.post(() -> {
                    dismissDialog();
                    Toast.makeText(this, "已发送 " + count + " 个文件到电脑 ✓", Toast.LENGTH_SHORT).show();
                    finish();
                });
            } catch (Exception e) {
                mainHandler.post(() -> {
                    dismissDialog();
                    Toast.makeText(this, "发送失败：" + e.getMessage(), Toast.LENGTH_LONG).show();
                    finish();
                });
            }
        }).start();
    }

    private void uploadSingleUri(Uri uri, String fallbackMime, int idx, int total) throws Exception {
        ContentResolver cr = getContentResolver();
        String mime = cr.getType(uri);
        if (mime == null || mime.isEmpty()) {
            mime = (fallbackMime != null && !fallbackMime.contains("*")) ? fallbackMime : "application/octet-stream";
        }

        String displayName = null;
        long size = -1;
        try (Cursor c = cr.query(uri, new String[] { OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE }, null, null, null)) {
            if (c != null && c.moveToFirst()) {
                int nameIdx = c.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                int sizeIdx = c.getColumnIndex(OpenableColumns.SIZE);
                if (nameIdx >= 0) displayName = c.getString(nameIdx);
                if (sizeIdx >= 0 && !c.isNull(sizeIdx)) size = c.getLong(sizeIdx);
            }
        } catch (Exception ignored) {}

        if (displayName == null || displayName.trim().isEmpty()) {
            String ext = MimeTypeMap.getSingleton().getExtensionFromMimeType(mime);
            displayName = "share_" + System.currentTimeMillis() + (ext != null ? "." + ext : ".bin");
        }

        final String fname = displayName;
        mainHandler.post(() -> {
            if (progressDialog != null) {
                progressDialog.setMessage("(" + idx + "/" + total + ") " + fname);
                progressDialog.setProgress(0);
            }
        });

        File tempFile = null;
        InputStream stream = null;
        try {
            if (size <= 0) {
                // Unknown size from content provider: copy to temp cache file to get exact size
                tempFile = File.createTempFile("qd_share_", ".tmp", getCacheDir());
                try (InputStream raw = cr.openInputStream(uri);
                     FileOutputStream out = new FileOutputStream(tempFile)) {
                    if (raw == null) throw new IOException("无法读取分享的文件");
                    byte[] buf = new byte[32 * 1024];
                    int n;
                    while ((n = raw.read(buf)) != -1) {
                        out.write(buf, 0, n);
                    }
                }
                size = tempFile.length();
                stream = new FileInputStream(tempFile);
            } else {
                stream = cr.openInputStream(uri);
                if (stream == null) throw new IOException("无法读取分享的文件");
            }

            final long totalBytes = size;
            ApiClient.uploadStream(this, fname, mime, totalBytes, stream, (done, tot) -> {
                int pct = tot > 0 ? (int) Math.min(100, (done * 100) / tot) : 0;
                mainHandler.post(() -> {
                    if (progressDialog != null) {
                        progressDialog.setProgress(pct);
                    }
                });
            });
        } finally {
            if (stream != null) {
                try { stream.close(); } catch (Exception ignored) {}
            }
            if (tempFile != null) {
                tempFile.delete();
            }
        }
    }

    private void dismissDialog() {
        if (progressDialog != null && progressDialog.isShowing()) {
            try { progressDialog.dismiss(); } catch (Exception ignored) {}
        }
    }

    @Override
    protected void onDestroy() {
        dismissDialog();
        super.onDestroy();
    }
}
