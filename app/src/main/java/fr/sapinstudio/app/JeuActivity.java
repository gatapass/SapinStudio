package fr.sapinstudio.app;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.Insets;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.Uri;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.os.Bundle;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.webkit.JavascriptInterface;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;

import org.json.JSONObject;

import java.io.IOException;
import java.net.DatagramSocket;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.NetworkInterface;
import java.net.Socket;
import java.net.SocketException;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.Closeable;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.DatagramPacket;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.nio.charset.StandardCharsets;
import java.util.Random;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;

/** Le jeu Sapinova (assets/jeu.html). Il tourne dans son propre processus :
 *  Sapin Studio peut se fermer complètement pendant la partie. */
public class JeuActivity extends Activity {
    /** Vrai si Sapin Studio s'est fermé en ouvrant le jeu. */
    static final String ALONE = "alone";
    static final String LANG = "lang";
    private static boolean suffix;
    private static final String HOST = "sapinova.invalid"; // adresse fictive, rien ne sort du téléphone
    private WebView web;
    private Link link;
    private WifiManager.MulticastLock lock;
    private final ExecutorService post = Executors.newSingleThreadExecutor();
    private volatile int silent;             // messages restés sans réponse
    private int top; // hauteur de l'encoche, pour que le texte reste lisible

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        if (Build.VERSION.SDK_INT >= 28) {
            WindowManager.LayoutParams p = getWindow().getAttributes();
            p.layoutInDisplayCutoutMode = Build.VERSION.SDK_INT >= 30 ? WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_ALWAYS : WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES;
            getWindow().setAttributes(p);
        }
        if (Build.VERSION.SDK_INT >= 30) getWindow().setDecorFitsSystemWindows(false);
        link = new Link((type, data) -> runOnUiThread(() -> {
            if (web != null) web.evaluateJavascript("window.lanEvent&&lanEvent(" + JSONObject.quote(type) + "," + JSONObject.quote(data) + ")", null);
        }), new WifiBinder());
        WifiManager wifi = (WifiManager) getApplicationContext().getSystemService(Context.WIFI_SERVICE);
        if (wifi != null) { lock = wifi.createMulticastLock("sapinova"); lock.setReferenceCounted(false); }

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.rgb(7, 26, 43));
        if (Build.VERSION.SDK_INT >= 28 && !suffix) {
            suffix = true;          // deux processus ne partagent pas les mêmes fichiers
            WebView.setDataDirectorySuffix("jeu");
        }
        web = new WebView(this);
        web.setBackgroundColor(Color.rgb(7, 26, 43));
        web.setOverScrollMode(View.OVER_SCROLL_NEVER);
        web.setHapticFeedbackEnabled(false);
        web.setOnLongClickListener(v -> true);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setTextZoom(100);
        web.addJavascriptInterface(new Bridge(), "Lan");
        web.addJavascriptInterface(new Tree(), "Sapin");
        web.setWebViewClient(new Files());
        root.addView(web);
        // Le jeu occupe tout l'écran, encoche comprise ; seul le clavier le repousse.
        root.setOnApplyWindowInsetsListener((v, i) -> {
            int cut = 0;
            if (Build.VERSION.SDK_INT >= 30) {
                Insets k = i.getInsets(WindowInsets.Type.ime());
                v.setPadding(0, 0, 0, k.bottom);
                cut = i.getInsets(WindowInsets.Type.displayCutout()).top;
            } else if (Build.VERSION.SDK_INT >= 28 && i.getDisplayCutout() != null) {
                cut = i.getDisplayCutout().getSafeInsetTop();
            }
            top = Math.round(cut / getResources().getDisplayMetrics().density);
            sendTop();
            return i;
        });
        setContentView(root);
        web.loadUrl("https://" + HOST + "/jeu.html?lang="
                + Uri.encode(String.valueOf(getIntent().getStringExtra(LANG))));
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);          // Sapin Studio est peut-être ouvert, cette fois
        silent = 0;
    }

    private void sendTop() {
        if (web != null) web.evaluateJavascript("document.documentElement.style.setProperty('--top','" + top + "px')", null);
    }

    @Override
    public void onWindowFocusChanged(boolean focus) {
        super.onWindowFocusChanged(focus);
        if (focus) hideBars();
    }

    private void hideBars() {
        if (Build.VERSION.SDK_INT >= 30) {
            WindowInsetsController c = getWindow().getInsetsController();
            if (c != null) {
                c.setSystemBarsBehavior(WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
                c.hide(WindowInsets.Type.systemBars());
            }
        } else {
            getWindow().getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY | View.SYSTEM_UI_FLAG_FULLSCREEN | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                    | View.SYSTEM_UI_FLAG_LAYOUT_STABLE | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION);
        }
    }

    @Override protected void onPause() { super.onPause(); if (web != null) web.onPause(); }
    @Override protected void onResume() { super.onResume(); if (web != null) web.onResume(); hideBars(); }

    @Override
    protected void onDestroy() {
        link.leave();
        if (lock != null && lock.isHeld()) lock.release();
        if (web != null) { web.destroy(); web = null; }
        post.shutdownNow();
        super.onDestroy();
        if (isFinishing()) android.os.Process.killProcess(android.os.Process.myPid());
    }

    /** Quitte le jeu ; rouvre Sapin Studio s'il le faut. */
    private void leaveGame(boolean studio) {
        if (studio) {
            startActivity(new Intent(this, MainActivity.class)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
        }
        finishAndRemoveTask();
    }

    /** Retour : l'écran précédent du jeu, ou quitter depuis le menu. */
    @Override
    public void onBackPressed() {
        if (web == null) { leaveGame(false); return; }
        web.evaluateJavascript("!!(window.appBack&&appBack())", r -> { if (!"true".equals(r)) leaveGame(!getIntent().getBooleanExtra(ALONE, false)); });
    }

    /** Sert les fichiers du jeu depuis l'appli et bloque tout le reste. */
    private final class Files extends WebViewClient {
        @Override
        public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest r) {
            String path = r.getUrl().getPath();
            if (HOST.equals(r.getUrl().getHost()) && path != null && !path.contains("..")) {
                try { return new WebResourceResponse(mime(path), path.endsWith(".ttf") ? null : "UTF-8", getAssets().open(path.substring(1))); }
                catch (IOException x) { /* fichier absent */ }
            }
            return new WebResourceResponse("text/plain", "UTF-8", 404, "Absent", Collections.emptyMap(), new java.io.ByteArrayInputStream(new byte[0]));
        }

        @Override public void onPageFinished(WebView v, String url) { sendTop(); }

        @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) { return true; }

        @Override
        public boolean onRenderProcessGone(WebView v, RenderProcessGoneDetail d) {
            web = null;
            v.destroy();
            recreate();
            return true;
        }

        private String mime(String p) {
            return p.endsWith(".html") ? "text/html" : p.endsWith(".js") ? "text/javascript" : p.endsWith(".json") ? "application/json" : p.endsWith(".ttf") ? "font/ttf" : "application/octet-stream";
        }
    }

    /** Lien avec Sapin Studio, sur ce téléphone ou sur celui qu'on télécommande. */
    private final class Tree {
        @JavascriptInterface
        public void tell(String json) {
            if (silent > 3 && silent++ % 40 != 0) return;   // personne : on n'insiste pas
            if (post.isShutdown()) return;
            post.execute(() -> silent = Remote.send(JeuActivity.this, json) ? 0 : Math.max(1, silent + 1));
        }

        @JavascriptInterface
        public void back() { runOnUiThread(() -> leaveGame(true)); }
    }

    /** Fonctions appelées par le jeu. */
    private final class Bridge {
        /** Ouvre une partie et renvoie son code, ou une chaîne vide sans Wi-Fi. */
        @JavascriptInterface
        public String host() {
            List<String> ips = localIps();
            if (ips.isEmpty()) return "";
            if (lock != null) lock.acquire();
            String code = Link.codeFor(ips.get(0));
            return link.host(code) ? code : "";
        }

        @JavascriptInterface
        public boolean join(String code) {
            List<String> ips = localIps();
            if (ips.isEmpty() || !code.matches("[1-9][0-9]{3}")) return false;
            link.join(code, ips);
            return true;
        }

        @JavascriptInterface public void send(String json) { link.send(json); }

        @JavascriptInterface
        public void leave() {
            link.leave();
            if (lock != null && lock.isHeld()) lock.release();
        }
    }

    /** Adresses Wi-Fi ou partage de connexion ; les réseaux mobiles et VPN sont écartés. */
    private static List<String> localIps() {
        List<String> first = new ArrayList<>(), rest = new ArrayList<>();
        try {
            for (NetworkInterface n : Collections.list(NetworkInterface.getNetworkInterfaces())) {
                String name = n.getName();
                if (!n.isUp() || n.isLoopback() || name.matches("(rmnet|r_rmnet|ccmni|tun|ppp|dummy|v4-|clat|p2p).*")) continue;
                for (InetAddress a : Collections.list(n.getInetAddresses()))
                    if (a instanceof Inet4Address && a.isSiteLocalAddress()) (name.matches("(wlan|swlan|ap|softap).*") ? first : rest).add(a.getHostAddress());
            }
        } catch (SocketException x) { /* pas de réseau */ }
        first.addAll(rest);
        return first;
    }

    private final class WifiBinder implements Link.Binder {
        private Network wifi() {
            ConnectivityManager m = (ConnectivityManager) getSystemService(Context.CONNECTIVITY_SERVICE);
            if (m != null) for (Network n : m.getAllNetworks()) {
                NetworkCapabilities c = m.getNetworkCapabilities(n);
                if (c != null && c.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) && !c.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) return n;
            }
            return null;
        }
        @Override public void tcp(Socket s) throws IOException { Network n = wifi(); if (n != null) n.bindSocket(s); }
        @Override public void udp(DatagramSocket s) throws IOException { Network n = wifi(); if (n != null) n.bindSocket(s); }
    }
}

/**
 * Liaison directe entre deux téléphones du même Wi-Fi, sans Internet.
 * Le code à 4 chiffres contient la fin de l'adresse de l'hôte (code modulo 256) :
 * l'autre téléphone peut donc l'appeler directement. Si le réseau est découpé
 * autrement, il lance en plus un appel à tout le réseau.
 */
final class Link {
    interface Listener { void on(String type, String data); }

    /** Permet de forcer le passage par le Wi-Fi quand les données mobiles sont actives. */
    interface Binder { void tcp(Socket s) throws IOException; void udp(DatagramSocket s) throws IOException; }

    static final int PORT = 47610;
    private static final int MAX_LINE = 65536;

    private final Listener out;
    private final Binder binder;
    private int epoch;
    private ServerSocket server;
    private DatagramSocket beacon;
    private Peer peer;

    Link(Listener out, Binder binder) { this.out = out; this.binder = binder; }

    static String codeFor(String ip) {
        int last = Integer.parseInt(ip.substring(ip.lastIndexOf('.') + 1));
        int low = (1000 - last + 255) / 256, high = (9999 - last) / 256;
        return String.valueOf(last + 256 * (low + new Random().nextInt(high - low + 1)));
    }

    /** Ouvre une partie. Renvoie faux si le port est indisponible. */
    boolean host(String code) {
        leave();
        final int e;
        final ServerSocket s;
        try {
            s = new ServerSocket();
            s.setReuseAddress(true);
            s.bind(new InetSocketAddress(PORT));
        } catch (IOException x) { return false; }
        synchronized (this) { e = ++epoch; server = s; }
        thread(() -> {
            while (alive(e)) {
                try {
                    Socket c = s.accept();
                    thread(() -> welcome(c, code, e));
                } catch (IOException x) { if (s.isClosed()) return; }
            }
        });
        thread(() -> answer(code, e));
        return true;
    }

    private void welcome(Socket c, String code, int e) {
        try {
            c.setSoTimeout(3000);
            InputStream in = new BufferedInputStream(c.getInputStream());
            String hello = line(in);
            String reply = !("SAPINOVA1 " + code).equals(hello) ? "NON" : "OK";
            Peer p = new Peer(c, in);
            if (reply.equals("OK")) synchronized (this) {
                if (e != epoch) reply = "NON";
                else if (peer != null) reply = "PLEIN";
                else peer = p;
            }
            c.getOutputStream().write((reply + "\n").getBytes(StandardCharsets.UTF_8));
            if (reply.equals("OK")) p.run(e); else c.close();
        } catch (IOException x) { close(c); drop(c); }
    }

    /** Répond aux téléphones qui cherchent cette partie sur le réseau. */
    private void answer(String code, int e) {
        try {
            DatagramSocket d = new DatagramSocket(null);
            d.setReuseAddress(true);
            d.bind(new InetSocketAddress(PORT));
            synchronized (this) { if (e != epoch) { d.close(); return; } beacon = d; }
            byte[] ask = ("SAPINOVA? " + code).getBytes(StandardCharsets.UTF_8), ok = ("SAPINOVA! " + code).getBytes(StandardCharsets.UTF_8);
            byte[] b = new byte[64];
            while (alive(e)) {
                DatagramPacket p = new DatagramPacket(b, b.length);
                d.receive(p);
                if (new String(b, 0, p.getLength(), StandardCharsets.UTF_8).equals(new String(ask, StandardCharsets.UTF_8)))
                    d.send(new DatagramPacket(ok, ok.length, p.getSocketAddress()));
            }
        } catch (IOException x) { /* l'appel direct par le code reste possible */ }
    }

    /** Rejoint une partie et se reconnecte tout seul tant qu'on n'a pas quitté. */
    void join(String code, List<String> myIps) {
        leave();
        final int e;
        synchronized (this) { e = ++epoch; }
        thread(() -> {
            long since = System.nanoTime();
            boolean told = false;
            while (alive(e)) {
                boolean linked = false;
                for (String ip : myIps) {
                    if (!alive(e)) return;
                    String target = ip.substring(0, ip.lastIndexOf('.') + 1) + Integer.parseInt(code) % 256;
                    if (linked = call(target, code, e)) break;
                }
                if (!linked && alive(e)) {
                    String found = search(code, myIps);
                    linked = found != null && call(found, code, e);
                }
                if (linked) { since = System.nanoTime(); told = false; }
                else if (!told && System.nanoTime() - since > 7_000_000_000L && alive(e)) { told = true; out.on("absent", ""); }
                pause(400);
            }
        });
    }

    /** Appelle l'hôte ; ne revient qu'une fois la liaison terminée (vrai) ou impossible (faux). */
    private boolean call(String host, String code, int e) {
        Socket s = new Socket();
        try {
            binder.tcp(s);
            s.connect(new InetSocketAddress(host, PORT), 900);
            s.setSoTimeout(3000);
            s.getOutputStream().write(("SAPINOVA1 " + code + "\n").getBytes(StandardCharsets.UTF_8));
            InputStream in = new BufferedInputStream(s.getInputStream());
            String reply = line(in);
            if ("PLEIN".equals(reply)) out.on("plein", "");
            if (!"OK".equals(reply)) { s.close(); return false; }
            Peer p = new Peer(s, in);
            synchronized (this) { if (e != epoch) { s.close(); return false; } peer = p; }
            p.run(e);
            return true;
        } catch (IOException x) { close(s); return false; }
    }

    private String search(String code, List<String> myIps) {
        try (DatagramSocket d = new DatagramSocket()) {
            binder.udp(d);
            d.setBroadcast(true);
            d.setSoTimeout(700);
            byte[] ask = ("SAPINOVA? " + code).getBytes(StandardCharsets.UTF_8);
            String[] to = new String[myIps.size() + 1];
            to[0] = "255.255.255.255";
            for (int i = 0; i < myIps.size(); i++) to[i + 1] = myIps.get(i).substring(0, myIps.get(i).lastIndexOf('.') + 1) + "255";
            for (String t : to) try { d.send(new DatagramPacket(ask, ask.length, InetAddress.getByName(t), PORT)); } catch (IOException x) { /* adresse suivante */ }
            byte[] b = new byte[64];
            DatagramPacket p = new DatagramPacket(b, b.length);
            d.receive(p);
            return new String(b, 0, p.getLength(), StandardCharsets.UTF_8).equals("SAPINOVA! " + code) ? p.getAddress().getHostAddress() : null;
        } catch (IOException x) { return null; }
    }

    void send(String json) {
        Peer p;
        synchronized (this) { p = peer; }
        if (p != null && json.indexOf('\n') < 0) p.queue.offer(json);
    }

    void leave() {
        Peer p; ServerSocket s; DatagramSocket d;
        synchronized (this) { epoch++; p = peer; s = server; d = beacon; peer = null; server = null; beacon = null; }
        // Android interdit de fermer une connexion depuis le fil de l'écran
        if (p != null || s != null || d != null) {
            if (d != null) d.close();
            close(s);
            if (p != null) thread(() -> close(p.socket));
        }
    }

    private synchronized boolean alive(int e) { return e == epoch; }

    private synchronized void drop(Socket s) { if (peer != null && peer.socket == s) peer = null; }

    private final class Peer {
        final Socket socket; final InputStream in;
        final LinkedBlockingQueue<String> queue = new LinkedBlockingQueue<>(200);
        Peer(Socket s, InputStream in) { socket = s; this.in = in; }

        void run(int e) {
            try {
                socket.setTcpNoDelay(true);
                socket.setSoTimeout(7000);
                OutputStream o = socket.getOutputStream();
                thread(() -> {
                    try {
                        while (!socket.isClosed()) { // une ligne vide toutes les 2 s prouve qu'on est encore là
                            String m = queue.poll(2, TimeUnit.SECONDS);
                            o.write(((m == null ? "" : m) + "\n").getBytes(StandardCharsets.UTF_8));
                            o.flush();
                        }
                    } catch (IOException | InterruptedException x) { close(socket); }
                });
                if (alive(e)) out.on("up", "");
                while (alive(e)) {
                    String m = line(in);
                    if (m == null) break;
                    if (!m.isEmpty() && alive(e)) out.on("msg", m);
                }
            } catch (IOException x) { /* liaison perdue */ }
            close(socket);
            drop(socket);
            if (alive(e)) out.on("down", "");
        }
    }

    private static String line(InputStream in) throws IOException {
        ByteArrayOutputStream b = new ByteArrayOutputStream();
        for (int c; (c = in.read()) >= 0; ) {
            if (c == '\n') return new String(b.toByteArray(), StandardCharsets.UTF_8);
            if (b.size() >= MAX_LINE) throw new IOException("ligne trop longue");
            b.write(c);
        }
        return null;
    }

    private static void close(Closeable c) { try { if (c != null) c.close(); } catch (IOException x) { /* déjà fermé */ } }
    private static void pause(long ms) { try { Thread.sleep(ms); } catch (InterruptedException x) { /* on continue */ } }
    private static void thread(Runnable r) { Thread t = new Thread(r, "sapinova-wifi"); t.setDaemon(true); t.start(); }
}
