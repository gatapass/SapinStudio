package fr.sapinstudio.app;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.PowerManager;
import android.provider.Settings;
import android.view.WindowManager;
import android.widget.FrameLayout;
import android.widget.TextView;
import android.widget.Toast;
import android.app.AlertDialog;
import android.view.Gravity;
import java.io.OutputStream;
import android.util.Base64;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebView;
import android.webkit.WebViewClient;

public class MainActivity extends Activity {
    private static final String PAGE = "http://127.0.0.1:8765/";
    private WebView web;
    private ValueCallback<Uri[]> fileAnswer;
    private PermissionRequest micRequest;
    private byte[] pendingFile;

    /** Enregistre un fichier (export de listes, GIF...) via le sélecteur Android. */
    public class SaveBridge {
        @JavascriptInterface
        public void saveText(String name, String mime, String text) {
            save(name, mime, text.getBytes(java.nio.charset.StandardCharsets.UTF_8));
        }

        @JavascriptInterface
        public void saveB64(String name, String mime, String data) {
            save(name, mime, Base64.decode(data, Base64.DEFAULT));
        }
    }

    /** Mode « télécommande avec cette application » : on pilote l'autre téléphone. */
    public class RemoteBridge {
        @JavascriptInterface
        public void enable(String address, String pin) {
            String url = Remote.clean(address);
            if (url.isEmpty()) return;
            Remote.prefs(MainActivity.this).edit().putBoolean("on", true)
                    .putString("url", url).putString("pin", pin == null ? "" : pin.trim())
                    .putString("cookie", "").commit();
            runOnUiThread(() -> Toast.makeText(MainActivity.this,
                    "Mode télécommande activé : rouvre l'appli", Toast.LENGTH_LONG).show());
            // le moteur de ce téléphone s'arrête (et ferme l'appli) : à la prochaine
            // ouverture, l'appli sera la télécommande
            startService(new Intent(MainActivity.this, SapinService.class)
                    .setAction(SapinService.STOP));
        }
    }

    private String target() {
        return Remote.on(this) ? Remote.url(this) : PAGE;
    }

    private void remoteMenu() {
        new AlertDialog.Builder(this)
                .setTitle("Télécommande")
                .setItems(new String[]{"Recharger", "Quitter le mode télécommande"},
                        (dialog, which) -> {
                            if (which == 0) {
                                web.loadUrl(target());
                            } else {
                                Remote.prefs(this).edit().putBoolean("on", false).commit();
                                recreate();
                            }
                        })
                .show();
    }

    private void save(final String name, final String mime, final byte[] data) {
        runOnUiThread(() -> {
            pendingFile = data;
            Intent ask = new Intent(Intent.ACTION_CREATE_DOCUMENT)
                    .addCategory(Intent.CATEGORY_OPENABLE)
                    .setType(mime)
                    .putExtra(Intent.EXTRA_TITLE, name);
            try {
                startActivityForResult(ask, 4);
            } catch (RuntimeException e) {
                pendingFile = null;
            }
        });
    }

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        // l'écran reste allumé quand l'appli est ouverte (mode musique)
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        web = new WebView(this);
        web.setBackgroundColor(0xff0d0f1c);
        web.getSettings().setJavaScriptEnabled(true);
        web.getSettings().setMediaPlaybackRequiresUserGesture(false);
        web.addJavascriptInterface(new SaveBridge(), "AndroidSave");
        web.addJavascriptInterface(new RemoteBridge(), "AndroidRemote");
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri u = request.getUrl();
                if (u.getHost() == null || "127.0.0.1".equals(u.getHost()) || "localhost".equals(u.getHost())) {
                    return false;
                }
                if (Remote.on(MainActivity.this)
                        && u.getHost().equals(Uri.parse(Remote.url(MainActivity.this)).getHost())) {
                    return false;
                }
                // les liens externes (page des versions...) s'ouvrent dans le navigateur
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, u));
                } catch (RuntimeException ignored) {
                    // aucun navigateur disponible
                }
                return true;
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request,
                                        WebResourceError error) {
                // Le moteur met quelques secondes à démarrer : on réessaie
                if (request.isForMainFrame()) {
                    view.loadDataWithBaseURL(null, "<body style='background:#0d0f1c;color:#fff;"
                            + "font:20px sans-serif;text-align:center;padding-top:40vh'>"
                            + (Remote.on(MainActivity.this) ? "Connexion au sapin..." : "Démarrage...")
                            + "</body>", "text/html", "utf-8", null);
                    view.postDelayed(() -> view.loadUrl(target()), Remote.on(MainActivity.this) ? 2500 : 1000);
                }
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            /** Le mode musique écoute avec le micro du téléphone. */
            @Override
            public void onPermissionRequest(final PermissionRequest request) {
                runOnUiThread(() -> {
                    if (checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                            == PackageManager.PERMISSION_GRANTED) {
                        request.grant(request.getResources());
                    } else {
                        micRequest = request;
                        requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, 3);
                    }
                });
            }

            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> answer,
                                             FileChooserParams params) {
                fileAnswer = answer;
                Intent pick = new Intent(Intent.ACTION_GET_CONTENT)
                        .addCategory(Intent.CATEGORY_OPENABLE)
                        .setType("*/*");
                try {
                    startActivityForResult(pick, 2);
                } catch (RuntimeException e) {
                    fileAnswer = null;
                    return false;
                }
                return true;
            }
        });
        if (Remote.on(this)) {
            // simple télécommande : pas de moteur sur ce téléphone
            FrameLayout root = new FrameLayout(this);
            root.addView(web, new FrameLayout.LayoutParams(-1, -1));
            TextView gear = new TextView(this);
            gear.setText("⚙");
            gear.setTextColor(0xffffffff);
            gear.setTextSize(20);
            gear.setGravity(Gravity.CENTER);
            gear.setBackgroundColor(0x99222643);
            gear.setOnClickListener(v -> remoteMenu());
            FrameLayout.LayoutParams where = new FrameLayout.LayoutParams(70, 110);
            where.gravity = Gravity.CENTER_VERTICAL | Gravity.START;
            root.addView(gear, where);
            setContentView(root);
            web.loadUrl(target());
            return;
        }
        setContentView(web);

        Intent service = new Intent(this, SapinService.class);
        if (Build.VERSION.SDK_INT >= 26) {
            startForegroundService(service);
        } else {
            startService(service);
        }
        web.loadUrl(PAGE);

        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(
                Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 1);
        } else {
            askBattery();
        }
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] names, int[] results) {
        if (code == 3) {
            if (micRequest != null) {
                if (results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED) {
                    micRequest.grant(micRequest.getResources());
                } else {
                    micRequest.deny();
                }
                micRequest = null;
            }
            return;
        }
        askBattery();
    }

    /** Demande à Android de ne pas endormir l'application. */
    @SuppressLint("BatteryLife")
    private void askBattery() {
        PowerManager power = (PowerManager) getSystemService(Context.POWER_SERVICE);
        if (!power.isIgnoringBatteryOptimizations(getPackageName())) {
            try {
                startActivity(new Intent(
                        Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                        Uri.parse("package:" + getPackageName())));
            } catch (RuntimeException ignored) {
                // certains téléphones n'ont pas cet écran
            }
        }
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        if (request == 4) {
            if (result == RESULT_OK && data != null && data.getData() != null
                    && pendingFile != null) {
                try (OutputStream out = getContentResolver().openOutputStream(data.getData())) {
                    out.write(pendingFile);
                    Toast.makeText(this, "OK", Toast.LENGTH_SHORT).show();
                } catch (Exception e) {
                    Toast.makeText(this, "Erreur : " + e.getMessage(), Toast.LENGTH_LONG).show();
                }
            }
            pendingFile = null;
            return;
        }
        if (request == 2 && fileAnswer != null) {
            fileAnswer.onReceiveValue(
                    WebChromeClient.FileChooserParams.parseResult(result, data));
            fileAnswer = null;
        }
    }

    @Override
    public void onBackPressed() {
        if (web.canGoBack()) {
            web.goBack();
            return;
        }
        moveTaskToBack(true);
    }
}
