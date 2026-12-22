package xyz.yuchenhub.quickdrop;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.DownloadManager;
import android.app.ProgressDialog;
import android.content.ClipData;
import android.content.Context;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.CookieManager;
import android.webkit.DownloadListener;
import android.webkit.JavascriptInterface;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.Toast;

import java.io.File;
import java.net.URLDecoder;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

public class MainActivity extends Activity {
    private static final int REQ_FILE_CHOOSER = 1001;
    private static final int REQ_INSTALL_PERM = 1002;

    private WebView webView;
    private ProgressBar progressBar;
    private ValueCallback<Uri[]> fileCallback;
    private long lastBackPressMs = 0L;
    private File pendingInstallApk = null;
    private final Handler mainHandler = new Handler(Looper.getMainLooper());

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setLayoutParams(new ViewGroup.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.MATCH_PARENT
        ));

        progressBar = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        progressBar.setMax(100);
        int barHeight = Math.max(4, (int) (3 * getResources().getDisplayMetrics().density));
        progressBar.setLayoutParams(new LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, barHeight
        ));
        progressBar.getProgressDrawable().setTint(Color.parseColor("#2AAE67"));
        progressBar.setVisibility(View.GONE);
        root.addView(progressBar);

        webView = new WebView(this);
        webView.setLayoutParams(new LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, 0, 1.0f
        ));
        root.addView(webView);
        setContentView(root);

        setupWebView();
        webView.loadUrl(ApiClient.getServerUrl(this));

        // Silent background check for native APK hot-update
        mainHandler.postDelayed(() -> checkApkHotUpdate(false), 1500);
    }

    @SuppressWarnings("SetJavaScriptEnabled")
    private void setupWebView() {
        WebSettings ws = webView.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(true);
        ws.setDatabaseEnabled(true);
        ws.setAllowFileAccess(false);
        ws.setAllowContentAccess(true);
        ws.setCacheMode(WebSettings.LOAD_DEFAULT);
        ws.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        ws.setUserAgentString(ws.getUserAgentString() + " QuickDropAndroid/" + Config.VERSION_NAME);

        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(webView, false);

        webView.addJavascriptInterface(new NativeBridge(), "QuickDropNative");

        final String serverHost = Uri.parse(ApiClient.getServerUrl(this)).getHost();

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageStarted(WebView view, String url, Bitmap favicon) {
                progressBar.setVisibility(View.VISIBLE);
                injectNativeAuthIfNeeded(view);
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                progressBar.setVisibility(View.GONE);
                injectNativeAuthIfNeeded(view);
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                if (uri == null) return false;
                String scheme = uri.getScheme();
                String host = uri.getHost();
                if (("http".equalsIgnoreCase(scheme) || "https".equalsIgnoreCase(scheme))
                    && serverHost != null && serverHost.equalsIgnoreCase(host)) {
                    return false;
                }
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, uri));
                    return true;
                } catch (Exception ignored) {
                    return false;
                }
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request != null && request.isForMainFrame()) {
                    String retryHtml = "<!DOCTYPE html><html><head><meta charset='utf-8'>"
                        + "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                        + "<style>body{font-family:sans-serif;display:flex;flex-direction:column;align-items:center;"
                        + "justify-content:center;height:100vh;margin:0;background:#f4f6fb;color:#0f172a;text-align:center;padding:24px;}"
                        + "button{margin-top:18px;padding:12px 28px;border:none;border-radius:10px;background:#2AAE67;"
                        + "color:#fff;font-size:16px;font-weight:600;}</style></head><body>"
                        + "<h3>网络连接暂时不可达</h3>"
                        + "<p style='color:#64748b;font-size:14px'>请检查手机网络或稍后重试</p>"
                        + "<button onclick=\"location.replace('" + ApiClient.getServerUrl(MainActivity.this) + "')\">点击重试</button>"
                        + "</body></html>";
                    view.loadDataWithBaseURL(null, retryHtml, "text/html", "UTF-8", null);
                }
            }
        });

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int newProgress) {
                progressBar.setProgress(newProgress);
                if (newProgress >= 100) {
                    progressBar.setVisibility(View.GONE);
                }
            }

            @Override
            public boolean onShowFileChooser(WebView webView, ValueCallback<Uri[]> filePathCallback, FileChooserParams params) {
                if (fileCallback != null) {
                    fileCallback.onReceiveValue(null);
                }
                fileCallback = filePathCallback;

                Intent intent = new Intent(Intent.ACTION_GET_CONTENT);
                intent.addCategory(Intent.CATEGORY_OPENABLE);
                intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);

                String mime = "*/*";
                if (params != null && params.getAcceptTypes() != null) {
                    for (String t : params.getAcceptTypes()) {
                        if (t != null && t.startsWith("image/")) {
                            mime = "image/*";
                            break;
                        }
                    }
                }
                intent.setType(mime);
                try {
                    startActivityForResult(Intent.createChooser(intent, "选择图片或文件"), REQ_FILE_CHOOSER);
                    return true;
                } catch (Exception e) {
                    fileCallback = null;
                    Toast.makeText(MainActivity.this, "无法打开文件选择器", Toast.LENGTH_SHORT).show();
                    return false;
                }
            }
        });

        webView.setDownloadListener(new DownloadListener() {
            @Override
            public void onDownloadStart(String url, String userAgent, String contentDisposition, String mimetype, long contentLength) {
                try {
                    String filename = extractFilename(url, contentDisposition, mimetype);
                    DownloadManager.Request req = new DownloadManager.Request(Uri.parse(url));
                    req.setTitle(filename);
                    req.setDescription("文件传输助手正在下载");
                    if (mimetype != null && !mimetype.isEmpty()) {
                        req.setMimeType(mimetype);
                    }
                    req.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
                    req.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, filename);
                    DownloadManager dm = (DownloadManager) getSystemService(Context.DOWNLOAD_SERVICE);
                    if (dm != null) {
                        dm.enqueue(req);
                        Toast.makeText(MainActivity.this, "已开始下载：" + filename, Toast.LENGTH_SHORT).show();
                    }
                } catch (Exception e) {
                    try {
                        startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
                    } catch (Exception ignored) {
                        Toast.makeText(MainActivity.this, "下载启动失败", Toast.LENGTH_SHORT).show();
                    }
                }
            }
        });
    }

    private void injectNativeAuthIfNeeded(WebView view) {
        String token = ApiClient.getSavedToken(this);
        String devJson = ApiClient.getSavedDeviceJson(this);
        if (token == null || token.isEmpty()) return;
        String js = "(function(){try{"
            + "if(!localStorage.getItem('qd_device_token_v1')){"
            + "localStorage.setItem('qd_device_token_v1'," + org.json.JSONObject.quote(token) + ");"
            + (devJson != null && !devJson.isEmpty()
                ? "localStorage.setItem('qd_device_info_v1'," + org.json.JSONObject.quote(devJson) + ");"
                : "")
            + "}}catch(e){}})();";
        view.evaluateJavascript(js, null);
    }

    private String extractFilename(String url, String contentDisposition, String mimetype) {
        if (contentDisposition != null) {
            Matcher mStar = Pattern.compile("filename\\*=UTF-8''([^;\\s]+)", Pattern.CASE_INSENSITIVE).matcher(contentDisposition);
            if (mStar.find()) {
                try {
                    return URLDecoder.decode(mStar.group(1), "UTF-8");
                } catch (Exception ignored) {}
            }
            Matcher mPlain = Pattern.compile("filename=\"?([^\";]+)\"?", Pattern.CASE_INSENSITIVE).matcher(contentDisposition);
            if (mPlain.find()) {
                return mPlain.group(1).trim();
            }
        }
        return URLUtil.guessFileName(url, contentDisposition, mimetype);
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQ_FILE_CHOOSER) {
            if (fileCallback == null) return;
            Uri[] results = null;
            if (resultCode == RESULT_OK && data != null) {
                ClipData clip = data.getClipData();
                if (clip != null && clip.getItemCount() > 0) {
                    results = new Uri[clip.getItemCount()];
                    for (int i = 0; i < clip.getItemCount(); i++) {
                        results[i] = clip.getItemAt(i).getUri();
                    }
                } else if (data.getData() != null) {
                    results = new Uri[] { data.getData() };
                }
            }
            fileCallback.onReceiveValue(results);
            fileCallback = null;
        } else if (requestCode == REQ_INSTALL_PERM) {
            if (pendingInstallApk != null && pendingInstallApk.exists()) {
                if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O || getPackageManager().canRequestPackageInstalls()) {
                    launchApkInstaller(pendingInstallApk);
                } else {
                    Toast.makeText(this, "未授予安装权限，无法自动升级", Toast.LENGTH_LONG).show();
                }
            }
        }
    }

    @Override
    public void onBackPressed() {
        if (webView != null && webView.canGoBack()) {
            webView.goBack();
            return;
        }
        long now = System.currentTimeMillis();
        if (now - lastBackPressMs < 2000) {
            super.onBackPressed();
        } else {
            lastBackPressMs = now;
            Toast.makeText(this, "再按一次返回退出", Toast.LENGTH_SHORT).show();
        }
    }

    private void checkApkHotUpdate(boolean manual) {
        new Thread(() -> {
            try {
                ApiClient.UpdateInfo info = ApiClient.checkLatestApk(this);
                if (info.available && info.versionCode > Config.VERSION_CODE) {
                    mainHandler.post(() -> showUpdateDialog(info));
                } else if (manual) {
                    mainHandler.post(() -> Toast.makeText(this, "当前已是最新版本 v" + Config.VERSION_NAME, Toast.LENGTH_SHORT).show());
                }
            } catch (Exception e) {
                if (manual) {
                    mainHandler.post(() -> Toast.makeText(this, "检查更新失败：" + e.getMessage(), Toast.LENGTH_SHORT).show());
                }
            }
        }).start();
    }

    private void showUpdateDialog(ApiClient.UpdateInfo info) {
        if (isFinishing()) return;
        String msg = "发现新版本 v" + info.versionName
            + (info.notes != null && !info.notes.isEmpty() ? "\n\n更新内容：\n" + info.notes : "")
            + "\n\n点击立即更新将在应用内自动下载并原地覆盖安装。";
        new AlertDialog.Builder(this)
            .setTitle("软件热更新")
            .setMessage(msg)
            .setCancelable(true)
            .setNegativeButton("稍后再说", null)
            .setPositiveButton("立即热更新", (d, w) -> startApkDownloadAndInstall(info))
            .show();
    }

    @SuppressWarnings("deprecation")
    private void startApkDownloadAndInstall(ApiClient.UpdateInfo info) {
        ProgressDialog dlg = new ProgressDialog(this);
        dlg.setTitle("正在下载更新 v" + info.versionName);
        dlg.setProgressStyle(ProgressDialog.STYLE_HORIZONTAL);
        dlg.setMax(100);
        dlg.setCancelable(false);
        dlg.show();

        new Thread(() -> {
            File apkFile = new File(new File(getCacheDir(), "updates"), "quickdrop-v" + info.versionCode + ".apk");
            try {
                ApiClient.downloadUpdateApk(this, apkFile, info.sha256, (done, total) -> {
                    int pct = total > 0 ? (int) Math.min(100, (done * 100) / total) : 0;
                    mainHandler.post(() -> dlg.setProgress(pct));
                });
                mainHandler.post(() -> {
                    dlg.dismiss();
                    requestInstallApk(apkFile);
                });
            } catch (Exception e) {
                mainHandler.post(() -> {
                    dlg.dismiss();
                    Toast.makeText(this, "更新失败：" + e.getMessage(), Toast.LENGTH_LONG).show();
                });
            }
        }).start();
    }

    private void requestInstallApk(File apkFile) {
        pendingInstallApk = apkFile;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && !getPackageManager().canRequestPackageInstalls()) {
            new AlertDialog.Builder(this)
                .setTitle("需要允许安装权限")
                .setMessage("请在接下来的系统页面开启“允许来自此来源的应用”，返回后将自动完成升级。")
                .setPositiveButton("去开启", (d, w) -> {
                    Intent i = new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:" + getPackageName()));
                    startActivityForResult(i, REQ_INSTALL_PERM);
                })
                .setNegativeButton("取消", null)
                .show();
            return;
        }
        launchApkInstaller(apkFile);
    }

    private void launchApkInstaller(File apkFile) {
        Uri uri = ApkFileProvider.uriForUpdateApk(apkFile.getName());
        Intent intent = new Intent(Intent.ACTION_VIEW);
        intent.setDataAndType(uri, "application/vnd.android.package-archive");
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
        try {
            startActivity(intent);
        } catch (Exception e) {
            Toast.makeText(this, "拉起系统安装器失败：" + e.getMessage(), Toast.LENGTH_LONG).show();
        }
    }

    private final class NativeBridge {
        @JavascriptInterface
        public void saveDeviceAuth(String token, String deviceJson) {
            ApiClient.saveDeviceAuth(MainActivity.this, token, deviceJson);
        }

        @JavascriptInterface
        public String getAppVersion() {
            return Config.VERSION_NAME;
        }

        @JavascriptInterface
        public void checkUpdateNow() {
            mainHandler.post(() -> checkApkHotUpdate(true));
        }

        @JavascriptInterface
        public void reloadFresh() {
            mainHandler.post(() -> {
                webView.clearCache(true);
                webView.reload();
                Toast.makeText(MainActivity.this, "已刷新最新界面", Toast.LENGTH_SHORT).show();
            });
        }
    }
}
