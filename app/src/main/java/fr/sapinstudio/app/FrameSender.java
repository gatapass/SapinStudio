package fr.sapinstudio.app;

import android.util.Base64;

import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.InetAddress;
import java.util.ArrayDeque;
import java.util.concurrent.locks.LockSupport;

/** Envoie les images aux guirlandes, à l'heure exacte, dans un fil à part.
 *  Python prépare chaque image un peu en avance puis la dépose ici : le calcul
 *  et l'écran ne peuvent donc plus retarder ni couper un envoi en deux. */
public final class FrameSender {
    private static final int PORT = 7777;

    private static final class Frame {
        long due;
        byte[] data;
    }

    private final ArrayDeque<Frame> queue = new ArrayDeque<>();
    private final int port;
    private DatagramSocket socket;
    private final StringBuilder events = new StringBuilder();
    private String error = "";
    private long last, worst, worstPart, windowStart;
    private int frames, uneven, pauses;
    private long period = 72_000_000L;

    public FrameSender() {
        this(PORT);
    }

    FrameSender(int port) {
        this.port = port;
        Thread t = new Thread(this::loop, "sapin-envoi");
        t.setDaemon(true);
        t.setPriority(Thread.MAX_PRIORITY);
        t.start();
    }

    /** Dépose une image. due : heure d'envoi (secondes, horloge monotone).
     *  encoded : en base64, suite de morceaux [ip 4 octets][pause avant, µs, 4 octets]
     *  [taille 2 octets][contenu]. Une image vide sert seulement de repère. */
    public void submit(double due, double periodSeconds, String encoded) {
        Frame f = new Frame();
        f.due = (long) (due * 1e9);
        f.data = Base64.decode(encoded, Base64.DEFAULT);
        synchronized (queue) {
            period = (long) (periodSeconds * 1e9);
            while (queue.size() > 2100) queue.pollFirst();
            queue.addLast(f);
            queue.notifyAll();
        }
    }

    /** Oublie les images en attente (extinction). */
    public void clear() {
        synchronized (queue) {
            queue.clear();
        }
    }

    private void event(long end, long lasted, String what) {
        synchronized (events) {
            if (events.length() < 20_000) {
                events.append(end / 1e9).append(';').append(lasted / 100_000 / 10.0)
                        .append(';').append(what).append('|');
            }
        }
    }

    /** Accrocs relevés depuis le dernier appel : « fin (s);durée (ms);quoi| ». */
    public String events() {
        synchronized (events) {
            String out = events.toString();
            events.setLength(0);
            return out;
        }
    }

    /** Mesures depuis le dernier appel : images par seconde ; plus longue pause (ms) ;
     *  images irrégulières (%) ; plus long retard entre deux morceaux (ms) ;
     *  pauses de plus d'une demi-seconde ; dernière erreur. */
    public String stats() {
        synchronized (queue) {
            long now = System.nanoTime();
            double span = Math.max(.001, (now - windowStart) / 1e9);
            String out = Math.round(frames / span * 10) / 10.0 + ";"
                    + worst / 1_000_000 + ";"
                    + (frames == 0 ? 0 : Math.round(100f * uneven / frames)) + ";"
                    + Math.round(worstPart / 100_000.0) / 10.0 + ";" + pauses + ";"
                    + error.replace(';', ',').replace('\n', ' ');
            windowStart = now;
            frames = uneven = pauses = 0;
            worst = worstPart = 0;
            error = "";
            return out;
        }
    }

    private static void waitUntil(long when) {
        while (true) {
            long left = when - System.nanoTime();
            if (left <= 0) return;
            LockSupport.parkNanos(left > 300_000 ? left - 150_000 : 20_000);
        }
    }

    private void loop() {
        try {
            android.os.Process.setThreadPriority(
                    android.os.Process.THREAD_PRIORITY_URGENT_AUDIO);
        } catch (Throwable ignored) {
            // la priorité normale suffit
        }
        while (true) {
            Frame f;
            synchronized (queue) {
                while ((f = queue.peekFirst()) == null) {
                    try {
                        queue.wait();
                    } catch (InterruptedException e) {
                        return;
                    }
                }
            }
            if (f.due - System.nanoTime() > 60_000_000L) {
                LockSupport.parkNanos(50_000_000L);     // la file peut être vidée entre-temps
                continue;
            }
            waitUntil(f.due);
            synchronized (queue) {
                if (queue.peekFirst() != f) continue;       // vidée entre-temps
                queue.pollFirst();
                Frame next = queue.peekFirst();
                if (next != null && next.due < System.nanoTime()) {
                    event(System.nanoTime(), System.nanoTime() - f.due, "image sautée");
                    continue;
                }
                long now = System.nanoTime();
                if (last != 0) {
                    long gap = now - last;
                    worst = Math.max(worst, gap);
                    if (gap > 500_000_000L) pauses++;
                    if (Math.abs(gap - period) > period / 4) uneven++;
                }
                if (last != 0 && now - last > period * 5 / 4 && now - last < 5_000_000_000L) {
                    event(now, now - last, "trou entre deux images");
                }
                last = now;
                frames++;
            }
            try {
                send(f.data);
            } catch (Exception e) {
                synchronized (queue) {
                    error = String.valueOf(e.getMessage());
                }
                if (socket != null) socket.close();
                socket = null;
            }
        }
    }

    private void send(byte[] d) throws Exception {
        if (d.length == 0) return;
        if (socket == null) socket = new DatagramSocket();
        int p = 0;
        long sent = 0;
        while (p + 10 <= d.length) {
            byte[] ip = {d[p], d[p + 1], d[p + 2], d[p + 3]};
            long pause = ((d[p + 4] & 255L) << 24 | (d[p + 5] & 255L) << 16
                    | (d[p + 6] & 255L) << 8 | (d[p + 7] & 255L)) * 1000L;
            int size = (d[p + 8] & 255) << 8 | (d[p + 9] & 255);
            p += 10;
            if (sent != 0 && pause > 0) waitUntil(sent + pause);
            long now = System.nanoTime();
            if (sent != 0) {
                synchronized (queue) {
                    worstPart = Math.max(worstPart, now - sent - pause);
                }
            }
            socket.send(new DatagramPacket(d, p, size, InetAddress.getByAddress(ip), port));
            long took = System.nanoTime() - now;
            if (took > 5_000_000L) event(now + took, took, "Wi-Fi du téléphone bloqué");
            if (sent != 0 && now - sent - pause > 5_000_000L) {
                event(now, now - sent - pause, "morceau en retard");
            }
            sent = now;
            p += size;
        }
    }
}
