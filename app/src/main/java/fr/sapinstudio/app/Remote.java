package fr.sapinstudio.app;

import android.content.Context;
import android.content.SharedPreferences;

import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/** Envoie des ordres au moteur : celui de ce téléphone, ou celui de l'autre
 *  téléphone quand l'appli sert de télécommande. */
final class Remote {
    private static final String PREFS = "sapin_remote";

    private Remote() {
    }

    static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    static boolean on(Context c) {
        return prefs(c).getBoolean("on", false);
    }

    /** Adresse de la télécommande de l'autre téléphone, avec "http://" et "/" final. */
    static String url(Context c) {
        return prefs(c).getString("url", "");
    }

    static String clean(String raw) {
        String u = raw == null ? "" : raw.trim();
        if (u.isEmpty()) return "";
        if (!u.startsWith("http://") && !u.startsWith("https://")) u = "http://" + u;
        if (!u.endsWith("/")) u = u + "/";
        return u;
    }

    static String json(String what) {
        switch (what) {
            case "on":
                return "{\"do\":\"power\",\"on\":true}";
            case "off":
                return "{\"do\":\"power\",\"on\":false}";
            case "toggle":
                return "{\"do\":\"power\"}";
            case "prev":
                return "{\"do\":\"list_prev\"}";
            case "spark_up":
                return "{\"do\":\"spark_step\",\"delta\":10}";
            case "spark_down":
                return "{\"do\":\"spark_step\",\"delta\":-10}";
            case "random":
                return "{\"do\":\"mood\",\"name\":\"Aléatoire\"}";
            default:
                return "{\"do\":\"list_next\"}";
        }
    }

    /** L'autre téléphone répond-il ? Code HTTP, ou 0 s'il est injoignable (4 s au plus
     *  pour la connexion). À appeler hors du fil principal. */
    static int probe(String address) {
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(address).openConnection();
            conn.setConnectTimeout(4000);
            conn.setReadTimeout(4000);
            return conn.getResponseCode();
        } catch (Exception e) {
            return 0;
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    /** À appeler hors du fil principal. */
    static boolean send(Context c, String body) {
        SharedPreferences p = prefs(c);
        boolean remote = p.getBoolean("on", false);
        String base = remote ? p.getString("url", "") : "http://127.0.0.1:8765/";
        if (base.isEmpty()) return false;
        try {
            String cookie = remote ? p.getString("cookie", "") : "";
            String[] got = new String[2];
            int code = post(base, body, cookie, got);
            if (code == 403 && remote) {
                // pas encore (ou plus) autorisé : on se présente avec le code
                int pin = post(base + "pin", "{\"pin\":\"" + p.getString("pin", "") + "\"}",
                        "", got);
                if (pin == 200 && got[0] != null) {
                    cookie = got[0];
                    p.edit().putString("cookie", cookie).apply();
                    code = post(base, body, cookie, got);
                }
            }
            if (code == 200 && got[1] != null) {
                // le moteur renvoie son état : on garde la valeur du scintillement
                java.util.regex.Matcher m = java.util.regex.Pattern
                        .compile("\"spark_pct\"\\s*:\\s*(\\d+)").matcher(got[1]);
                if (m.find()) {
                    p.edit().putInt("spark", Integer.parseInt(m.group(1))).apply();
                }
                java.util.regex.Matcher l = java.util.regex.Pattern
                        .compile("\"lit\"\\s*:\\s*(true|false)").matcher(got[1]);
                if (l.find()) {
                    p.edit().putBoolean("lit", "true".equals(l.group(1))).apply();
                }
            }
            return code == 200;
        } catch (Exception e) {
            return false;
        }
    }

    private static int post(String address, String body, String cookie, String[] setCookie)
            throws Exception {
        HttpURLConnection conn = (HttpURLConnection) new URL(address).openConnection();
        try {
            conn.setConnectTimeout(3000);
            conn.setReadTimeout(5000);
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json");
            if (cookie != null && !cookie.isEmpty()) {
                conn.setRequestProperty("Cookie", "sapin_auth=" + cookie);
            }
            byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
            conn.setFixedLengthStreamingMode(bytes.length);
            try (OutputStream out = conn.getOutputStream()) {
                out.write(bytes);
            }
            int code = conn.getResponseCode();
            String header = conn.getHeaderField("Set-Cookie");
            if (setCookie != null) {
                setCookie[0] = null;
                if (header != null && header.startsWith("sapin_auth=")) {
                    int end = header.indexOf(';');
                    setCookie[0] = header.substring(11, end < 0 ? header.length() : end);
                }
            }
            InputStream in = code < 400 ? conn.getInputStream() : conn.getErrorStream();
            if (in != null) {
                java.io.ByteArrayOutputStream all = new java.io.ByteArrayOutputStream();
                byte[] buffer = new byte[4096];
                int n;
                while ((n = in.read(buffer)) >= 0) {
                    if (all.size() < 400000) all.write(buffer, 0, n);
                }
                in.close();
                if (setCookie != null && setCookie.length > 1) {
                    setCookie[1] = all.toString("UTF-8");
                }
            }
            return code;
        } finally {
            conn.disconnect();
        }
    }
}
