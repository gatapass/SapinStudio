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
import android.widget.Toast;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.widget.RemoteViews;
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
    /** Numéro de l'essai de connexion en cours : les réponses plus anciennes sont ignorées. */
    private volatile int attempt;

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
        /** Le sapin s'allume ou s'éteint : le bouton de la notification change de couleur. */
        @JavascriptInterface
        public void setLit(boolean lit) {
            Remote.prefs(MainActivity.this).edit().putBoolean("lit", lit).apply();
            Notif.refresh(MainActivity.this);
        }

        /** La valeur du scintillement a changé dans l'appli : la notification la reprend. */
        @JavascriptInterface
        public void setSpark(int value) {
            Remote.prefs(MainActivity.this).edit().putInt("spark", value).apply();
            Notif.refresh(MainActivity.this);
        }

        @JavascriptInterface
        public boolean isOn() {
            return Remote.on(MainActivity.this);
        }

        /** Bouton « Réessayer » de l'écran « Sapin introuvable ». */
        @JavascriptInterface
        public void retry() {
            runOnUiThread(MainActivity.this::connectRemote);
        }

        /** Ouvre le jeu Sapinova. « close » : Sapin Studio ne sert à rien en ce
         *  moment (ni direct, ni télécommande), il se ferme derrière le jeu. */
        @JavascriptInterface
        public void game(boolean close, String lang) {
            runOnUiThread(() -> {
                startActivity(new Intent(MainActivity.this, JeuActivity.class)
                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                        .putExtra(JeuActivity.ALONE, close)
                        .putExtra(JeuActivity.LANG, lang));
                if (close && !Remote.on(MainActivity.this)) {
                    web.postDelayed(() -> {     // le jeu s'affiche d'abord
                        startService(new Intent(MainActivity.this, SapinService.class)
                                .setAction(SapinService.STOP)
                                .putExtra(SapinService.GAME, true));
                        finishAndRemoveTask();
                    }, 700);
                }
            });
        }

        /** Ferme tout, comme « Forcer l'arrêt » : écran, moteur et notification. */
        @JavascriptInterface
        public void quit() {
            runOnUiThread(() -> {
                boolean engine = !Remote.on(MainActivity.this);
                if (engine) {
                    startService(new Intent(MainActivity.this, SapinService.class)
                            .setAction(SapinService.STOP));
                } else {
                    clearRemoteNotification();
                }
                finishAndRemoveTask();      // disparaît aussi des applis récentes
                if (!engine) {
                    new Thread(() -> {
                        SapinService.pause(500);
                        android.os.Process.killProcess(android.os.Process.myPid());
                    }).start();
                }
            });
        }

        /** Quitte le mode télécommande (case décochée dans Automatismes). */
        @JavascriptInterface
        public void disable() {
            Remote.prefs(MainActivity.this).edit().putBoolean("on", false).commit();
            runOnUiThread(() -> {
                clearRemoteNotification();
                recreate();
            });
        }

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

    /** Notification du mode télécommande : mêmes boutons, ils pilotent l'autre téléphone. */
    private void postRemoteNotification() {
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(
                Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            return;
        }
        NotificationManager manager =
                (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        manager.notify(2, Notif.build(this, true));
    }

    private void clearRemoteNotification() {
        NotificationManager manager =
                (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        manager.cancel(2);
    }

    /** Mode télécommande : cherche l'autre téléphone sans laisser l'écran noir. */
    private void connectRemote() {
        if (isDestroyed() || !Remote.on(this)) return;
        final int mine = ++attempt;
        final String url = Remote.url(this);
        remotePage(0, false);
        new Thread(() -> {
            final int code = Remote.probe(url);
            runOnUiThread(() -> {
                if (mine != attempt || isDestroyed() || !Remote.on(this)) return;
                if (code == 200) {
                    web.loadUrl(url);
                } else {
                    remoteMissing(code == 403);
                }
            });
        }).start();
    }

    /** Autre téléphone absent : on l'explique, et on réessaie seul de temps en temps. */
    private void remoteMissing(boolean refused) {
        final int mine = ++attempt;
        remotePage(refused ? 2 : 1, true);
        final String url = Remote.url(this);
        new Thread(() -> {
            while (true) {
                try {
                    Thread.sleep(5000);
                } catch (InterruptedException e) {
                    return;
                }
                if (mine != attempt || isDestroyed()) return;
                if (Remote.probe(url) == 200) {
                    runOnUiThread(() -> {
                        if (mine == attempt && !isDestroyed()) connectRemote();
                    });
                    return;
                }
            }
        }).start();
    }

    /** Textes : connexion, introuvable, refusé, conseil, réessayer, quitter. */
    private String[] remoteTexts() {
        switch (java.util.Locale.getDefault().getLanguage()) {
            case "fr":
                return new String[]{"Connexion au sapin...",
                    "Sapin introuvable",
                    "La télécommande est désactivée sur l'autre téléphone",
                    "Ce téléphone sert de télécommande. Vérifie que tu es sur le même Wi-Fi que l'autre téléphone et que Sapin Studio y est ouvert.",
                    "Réessayer", "Quitter le mode télécommande"};
            case "es":
                return new String[]{"Conectando con el árbol...",
                    "Árbol no encontrado",
                    "El mando a distancia está desactivado en el otro teléfono",
                    "Este teléfono sirve de mando a distancia. Comprueba que estás en la misma Wi-Fi que el otro teléfono y que Sapin Studio está abierto en él.",
                    "Reintentar", "Salir del modo mando a distancia"};
            case "de":
                return new String[]{"Verbindung zum Baum...",
                    "Baum nicht gefunden",
                    "Die Fernbedienung ist auf dem anderen Telefon ausgeschaltet",
                    "Dieses Telefon dient als Fernbedienung. Prüfe, ob du im selben WLAN wie das andere Telefon bist und Sapin Studio dort geöffnet ist.",
                    "Erneut versuchen", "Fernbedienungsmodus beenden"};
            case "pt":
                return new String[]{"Conectando à árvore...",
                    "Árvore não encontrada",
                    "O controle remoto está desativado no outro telefone",
                    "Este telefone serve de controle remoto. Verifique se você está no mesmo Wi-Fi que o outro telefone e se o Sapin Studio está aberto nele.",
                    "Tentar de novo", "Sair do modo controle remoto"};
            case "it":
                return new String[]{"Connessione all'albero...",
                    "Albero non trovato",
                    "Il telecomando è disattivato sull'altro telefono",
                    "Questo telefono fa da telecomando. Controlla di essere sullo stesso Wi-Fi dell'altro telefono e che Sapin Studio sia aperto lì.",
                    "Riprova", "Esci dalla modalità telecomando"};
            default:
                return new String[]{"Connecting to the tree...",
                    "Tree not found",
                    "Remote control is turned off on the other phone",
                    "This phone is used as a remote control. Check that you are on the same Wi-Fi as the other phone and that Sapin Studio is open on it.",
                    "Try again", "Leave remote control mode"};
        }
    }

    private void remotePage(int title, boolean help) {
        String[] t = remoteTexts();
        String button = "display:block;width:100%;margin:14px 0;padding:18px;border:0;"
                + "border-radius:14px;color:#fff;font:18px sans-serif;background:";
        web.loadDataWithBaseURL(null, "<html><head><meta name='viewport' "
                + "content='width=device-width,initial-scale=1'></head>"
                + "<body style='background:#0d0f1c;color:#fff;font:18px sans-serif;"
                + "text-align:center;padding:26vh 24px 0;margin:0'>"
                + "<div style='font-size:24px;margin-bottom:18px'>🎄 " + t[title] + "</div>"
                + (help ? "<p style='color:#b9bde0;line-height:1.45'>" + t[3] + "</p>"
                    + "<button style='" + button + "#4f55d8' onclick='AndroidRemote.retry()'>"
                    + t[4] + "</button>"
                    + "<button style='" + button + "#2a2e52' onclick='AndroidRemote.disable()'>"
                    + t[5] + "</button>" : "")
                + "</body></html>", "text/html", "utf-8", null);
    }

    private String target() {
        return Remote.on(this) ? Remote.url(this) : PAGE;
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
                if (request.isForMainFrame() && Remote.on(MainActivity.this)) {
                    remoteMissing(false);
                } else if (request.isForMainFrame()) {
                    view.loadDataWithBaseURL(null, "<body style='background:#0d0f1c;color:#fff;"
                            + "font:20px sans-serif;text-align:center;padding-top:40vh'>"
                            + "Démarrage..."
                            + "</body>", "text/html", "utf-8", null);
                    view.postDelayed(() -> view.loadUrl(target()), 1000);
                }
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                // télécommande : « retour » ne doit pas ramener à l'écran d'attente
                if (Remote.on(MainActivity.this) && Remote.url(MainActivity.this).equals(url)) {
                    view.clearHistory();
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
            setContentView(web);
            connectRemote();
            if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(
                    Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 1);
            } else {
                postRemoteNotification();
            }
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
        if (Remote.on(this)) {
            postRemoteNotification();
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
    protected void onDestroy() {
        attempt++;      // arrête la recherche de l'autre téléphone
        super.onDestroy();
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
