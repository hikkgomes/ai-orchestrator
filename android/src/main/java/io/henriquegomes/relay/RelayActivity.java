package io.henriquegomes.relay;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.net.Uri;
import android.net.http.SslError;
import android.os.Build;
import android.os.Bundle;
import android.provider.Settings;
import android.view.Gravity;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.webkit.CookieManager;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.SslErrorHandler;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;
import org.json.JSONObject;

/** Small native client: the shared Relay workspace, with independent Android alerts. */
public final class RelayActivity extends Activity {
    private static final int NOTIFICATION_PERMISSION = 100;
    private static final int ATTACHMENT_PICKER = 101;
    private static final int BACKGROUND = Color.rgb(17, 18, 30);
    private WebView web;
    private Button alerts;
    private ValueCallback<Uri[]> attachment;
    private SharedPreferences.OnSharedPreferenceChangeListener listener;

    private int dp(int value) { return Math.round(value * getResources().getDisplayMetrics().density); }

    @Override public void onCreate(Bundle saved) {
        super.onCreate(saved);
        RelayAlertService.channels(this);
        getWindow().setStatusBarColor(BACKGROUND);
        getWindow().setNavigationBarColor(BACKGROUND);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(BACKGROUND);
        if (Build.VERSION.SDK_INT >= 30) {
            getWindow().setDecorFitsSystemWindows(false);
            root.setOnApplyWindowInsetsListener((view, insets) -> {
                android.graphics.Insets bars = insets.getInsets(
                        WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
                android.graphics.Insets keyboard = insets.getInsets(WindowInsets.Type.ime());
                view.setPadding(bars.left, bars.top, bars.right, Math.max(bars.bottom, keyboard.bottom));
                return insets;
            });
        }
        LinearLayout bar = new LinearLayout(this);
        bar.setGravity(Gravity.CENTER_VERTICAL);
        bar.setPadding(dp(12), dp(3), dp(6), dp(3));
        TextView title = new TextView(this);
        title.setText("Relay");
        title.setTextSize(20);
        title.setTextColor(Color.WHITE);
        title.setTypeface(null, android.graphics.Typeface.BOLD);
        bar.addView(title, new LinearLayout.LayoutParams(0, dp(44), 1));
        title.setGravity(Gravity.CENTER_VERTICAL);
        alerts = button("Alerts");
        alerts.setOnClickListener(v -> alertOptions());
        bar.addView(alerts);
        Button server = button("Server");
        server.setOnClickListener(v -> serverOptions());
        bar.addView(server);
        root.addView(bar);
        web = new WebView(this);
        root.addView(web, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));
        configureWeb();
        setContentView(root);
        listener = (prefs, key) -> runOnUiThread(this::updateAlerts);
        RelaySettings.get(this).registerOnSharedPreferenceChangeListener(listener);
        updateAlerts();
        if (RelaySettings.origin(this).isEmpty()) {
            web.setBackgroundColor(BACKGROUND);
            web.post(this::connect);
        } else {
            open(getIntent());
        }
    }

    private Button button(String text) {
        Button button = new Button(this);
        button.setText(text);
        button.setAllCaps(false);
        button.setTextSize(13);
        button.setMinWidth(dp(68));
        button.setMinimumHeight(dp(44));
        return button;
    }

    private void configureWeb() {
        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(true); // Attachments selected by the user via the Android picker.
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setJavaScriptCanOpenWindowsAutomatically(false);
        settings.setSupportMultipleWindows(false);
        settings.setSafeBrowsingEnabled(true);
        settings.setUserAgentString(settings.getUserAgentString() + " RelayAndroid/1.0");
        WebView.setWebContentsDebuggingEnabled(false);
        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, false);
        web.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                String url = request.getUrl().toString();
                if (RelayOrigin.sameOrigin(RelaySettings.origin(RelayActivity.this), url)) return false;
                // External references are opened only by an explicit user gesture.
                String scheme = request.getUrl().getScheme();
                if (request.isForMainFrame() && request.hasGesture() &&
                        ("https".equalsIgnoreCase(scheme) || "http".equalsIgnoreCase(scheme) || "mailto".equalsIgnoreCase(scheme))) {
                    try { startActivity(new Intent(Intent.ACTION_VIEW, request.getUrl())); }
                    catch (RuntimeException ignored) { toast("No app can open this link."); }
                }
                return true;
            }
            @Override public void onReceivedSslError(WebView view, SslErrorHandler handler, SslError error) {
                handler.cancel();
                toast("Relay's HTTPS certificate could not be verified.");
            }
            @Override public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) {
                    toast("Relay could not load the workspace. Use Server → Reload to retry.");
                }
            }
            @Override public boolean onRenderProcessGone(WebView view, RenderProcessGoneDetail detail) {
                if (web != null && web.getParent() instanceof ViewGroup) {
                    ViewGroup parent = (ViewGroup) web.getParent();
                    int index = parent.indexOfChild(web);
                    ViewGroup.LayoutParams params = web.getLayoutParams();
                    parent.removeView(web);
                    web.destroy();
                    web = new WebView(RelayActivity.this);
                    configureWeb();
                    parent.addView(web, index, params);
                    String origin = RelaySettings.origin(RelayActivity.this);
                    if (!origin.isEmpty()) web.loadUrl(origin + "/");
                }
                return true;
            }
            @Override public void onPageFinished(WebView view, String url) {
                CookieManager.getInstance().flush();
            }
        });
        web.setDownloadListener((url, userAgent, contentDisposition, mimetype, contentLength) -> {
            if (!RelayOrigin.sameOrigin(RelaySettings.origin(RelayActivity.this), url)) return;
            try {
                android.app.DownloadManager.Request req = new android.app.DownloadManager.Request(Uri.parse(url));
                String cookie = CookieManager.getInstance().getCookie(url);
                if (cookie != null && !cookie.isEmpty()) req.addRequestHeader("Cookie", cookie);
                if (userAgent != null && !userAgent.isEmpty()) req.addRequestHeader("User-Agent", userAgent);
                String name = android.webkit.URLUtil.guessFileName(url, contentDisposition, mimetype);
                req.setTitle(name);
                req.setMimeType(mimetype);
                req.setNotificationVisibility(android.app.DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
                req.setDestinationInExternalPublicDir(android.os.Environment.DIRECTORY_DOWNLOADS, name);
                android.app.DownloadManager dm = (android.app.DownloadManager) getSystemService(DOWNLOAD_SERVICE);
                if (dm != null) {
                    dm.enqueue(req);
                    toast("Downloading " + name);
                }
            } catch (RuntimeException error) {
                toast("Could not download attachment.");
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback,
                                                       FileChooserParams params) {
                if (attachment != null) attachment.onReceiveValue(null);
                attachment = callback;
                try {
                    Intent picker = params.createIntent();
                    if (params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE) {
                        picker.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
                    }
                    startActivityForResult(picker, ATTACHMENT_PICKER);
                } catch (RuntimeException error) {
                    attachment.onReceiveValue(null);
                    attachment = null;
                    toast("No file picker is available.");
                }
                return true;
            }
        });
    }

    @Override protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == ATTACHMENT_PICKER && attachment != null) {
            Uri[] results = null;
            if (resultCode == RESULT_OK && data != null) {
                if (data.getClipData() != null && data.getClipData().getItemCount() > 0) {
                    int count = data.getClipData().getItemCount();
                    results = new Uri[count];
                    for (int i = 0; i < count; i++) {
                        results[i] = data.getClipData().getItemAt(i).getUri();
                    }
                } else {
                    results = WebChromeClient.FileChooserParams.parseResult(resultCode, data);
                }
            }
            attachment.onReceiveValue(results);
            attachment = null;
        }
    }

    private void connect() {
        EditText input = new EditText(this);
        input.setSingleLine(true);
        input.setInputType(android.text.InputType.TYPE_CLASS_TEXT | android.text.InputType.TYPE_TEXT_VARIATION_URI);
        input.setHint("https://your-relay-host");
        input.setText(RelaySettings.origin(this));
        input.setSelectAllOnFocus(true);
        LinearLayout field = new LinearLayout(this);
        field.setPadding(dp(20), 0, dp(20), 0);
        field.addView(input, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT));
        AlertDialog dialog = new AlertDialog.Builder(this).setTitle("Connect to Relay")
                .setMessage("Enter your Relay HTTPS address or paste the one-time pairing link from Connect phone.")
                .setView(field).setPositiveButton("Connect", null).setNegativeButton("Cancel", null).create();
        dialog.setOnShowListener(v -> dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(button -> {
            try {
                String address = RelayOrigin.pairingAddress(input.getText().toString());
                String origin = RelayOrigin.origin(address);
                if (!origin.equals(RelaySettings.origin(this))) RelayAlertService.pause(this);
                RelaySettings.get(this).edit().putString(RelaySettings.ORIGIN, origin).apply();
                web.loadUrl(address);
                dialog.dismiss();
            } catch (IllegalArgumentException error) { input.setError(error.getMessage()); }
        }));
        dialog.show();
    }

    private void serverOptions() {
        if (RelaySettings.origin(this).isEmpty()) { connect(); return; }
        new AlertDialog.Builder(this).setTitle("Relay server").setMessage(RelaySettings.origin(this))
                .setPositiveButton("Change / pair", (dialog, which) -> connect())
                .setNeutralButton("Reload", (dialog, which) -> web.reload())
                .setNegativeButton("Close", null).show();
    }

    private void updateAlerts() {
        if (alerts != null) alerts.setText(RelaySettings.enabled(this) ? "Alerts on" : "Alerts");
    }

    private void alertOptions() {
        if (RelaySettings.origin(this).isEmpty() || !RelayHttp.paired(RelaySettings.origin(this))) {
            new AlertDialog.Builder(this).setTitle("Pair Relay first")
                    .setMessage("Connect this app using a one-time code from Relay on your computer. Then enable alerts here.")
                    .setPositiveButton("OK", null).show();
            return;
        }
        boolean enabled = RelaySettings.enabled(this);
        String state = RelaySettings.get(this).getString(RelaySettings.STATUS, "Not enabled.");
        String[] options = {enabled ? "Pause background listener" : "Enable native alerts",
                "Send test alert", "Android notification settings", "Battery settings"};
        new AlertDialog.Builder(this).setTitle("Relay alerts — " + (enabled ? "enabled" : "paused"))
                .setItems(options, (dialog, index) -> {
                    if (index == 0) {
                        if (enabled) RelayAlertService.pause(this); else requestAlerts();
                    } else if (index == 1) sendTest();
                    else if (index == 2) openNotificationSettings();
                    else openAppSettings();
                }).setNeutralButton("Status", (dialog, which) -> new AlertDialog.Builder(this)
                        .setTitle("Connection status").setMessage(state + "\n\nFor prompt delivery with the screen off, "
                                + "allow Relay unrestricted battery use. Pausing keeps unread alerts on the server.")
                        .setPositiveButton("OK", null).show())
                .setNegativeButton("Close", null).show();
    }

    private void requestAlerts() {
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, NOTIFICATION_PERMISSION);
        } else enableAlerts();
    }

    private void enableAlerts() {
        if (!RelayAlertService.permitted(this)) {
            toast("Allow Relay notifications in Android settings first.");
            openNotificationSettings();
            return;
        }
        CookieManager.getInstance().flush();
        RelaySettings.get(this).edit().putBoolean(RelaySettings.LISTEN, true)
                .putString(RelaySettings.STATUS, "Connecting to your Relay server…").apply();
        try { RelayAlertService.start(this); }
        catch (RuntimeException error) {
            RelayAlertService.pause(this);
            toast("Android could not start the listener. Try again.");
        }
    }

    @Override public void onRequestPermissionsResult(int code, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(code, permissions, results);
        if (code == NOTIFICATION_PERMISSION && results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED)
            enableAlerts();
    }

    private void sendTest() {
        if (!RelaySettings.enabled(this)) { toast("Enable native alerts first."); return; }
        String origin = RelaySettings.origin(this);
        new Thread(() -> {
            try {
                new RelayHttp().request(origin, "POST", RelayHttp.INBOX + "/test", new JSONObject());
                runOnUiThread(() -> toast("Test alert queued. Check your notification tray."));
            } catch (Exception error) {
                runOnUiThread(() -> toast("Test could not be queued. Check the connection and try again."));
            }
        }, "Relay test alert").start();
    }

    private void openNotificationSettings() {
        startActivity(new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                .putExtra(Settings.EXTRA_APP_PACKAGE, getPackageName()));
    }

    private void openAppSettings() {
        startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                Uri.parse("package:" + getPackageName())));
    }

    private void toast(String message) { Toast.makeText(this, message, Toast.LENGTH_LONG).show(); }

    private void open(Intent intent) {
        String origin = RelaySettings.origin(this);
        if (origin.isEmpty()) return;
        String path = "/";
        if (intent != null && RelayAlertService.OPEN.equals(intent.getAction())
                && origin.equals(intent.getStringExtra("origin"))) {
            path = RelayOrigin.alertPath(intent.getStringExtra("path"));
        }
        web.loadUrl(origin + path);
    }

    @Override public void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        if (RelayAlertService.OPEN.equals(intent.getAction())) open(intent);
    }

    @Override public void onResume() {
        super.onResume();
        if (RelaySettings.enabled(this) && RelayAlertService.permitted(this)) {
            try { RelayAlertService.start(this); }
            catch (RuntimeException error) { RelaySettings.status(this, "Open Alerts to reconnect."); }
        }
        updateAlerts();
    }

    @Override public void onPause() {
        CookieManager.getInstance().flush();
        super.onPause();
    }

    @Override public void onBackPressed() {
        if (web != null && web.canGoBack()) web.goBack(); else super.onBackPressed();
    }

    @Override public void onDestroy() {
        if (listener != null) RelaySettings.get(this).unregisterOnSharedPreferenceChangeListener(listener);
        if (attachment != null) attachment.onReceiveValue(null);
        if (web != null) {
            if (web.getParent() instanceof ViewGroup) ((ViewGroup)web.getParent()).removeView(web);
            web.destroy();
        }
        super.onDestroy();
    }
}
