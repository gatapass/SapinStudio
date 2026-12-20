package fr.sapinstudio.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.os.IBinder;
import android.os.PowerManager;
import android.os.Process;
import android.util.Log;
import android.widget.RemoteViews;

import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

/** Fait tourner le moteur d'effets, même écran éteint. */
public class SapinService extends Service {
    static final String STOP = "fr.sapinstudio.app.STOP";
    static final String ORDER = "fr.sapinstudio.app.ORDER";
    private static final String CHANNEL = "sapin";

    private PowerManager.WakeLock wakeLock;
    private WifiManager.WifiLock wifiLock;
    private WifiManager.MulticastLock multicastLock;
    private boolean started;

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && STOP.equals(intent.getAction())) {
            quit();
            return START_NOT_STICKY;
        }
        if (intent != null && ORDER.equals(intent.getAction())) {
            // bouton de la notification : précédent, suivant ou ambiance au hasard
            final String what = intent.getStringExtra("what");
            final Context app = getApplicationContext();
            new Thread(() -> Remote.send(app, Remote.json(what == null ? "next" : what))).start();
            if (started) {
                return START_STICKY;
            }
        }
        showNotification();
        if (!started) {
            started = true;
            takeLocks();
            new Thread(() -> {
                try {
                    // les fils du moteur héritent de cette priorité élevée
                    Process.setThreadPriority(Process.THREAD_PRIORITY_URGENT_DISPLAY);
                } catch (RuntimeException ignored) {
                    // priorité non accordée : on continue
                }
                try {
                    python().callAttr("start", getFilesDir().getAbsolutePath());
                } catch (Throwable e) {
                    Log.e("SapinStudio", "Démarrage impossible", e);
                }
            }).start();
        }
        return START_STICKY;
    }

    private PendingIntent order(String what, int code) {
        return PendingIntent.getService(this, code,
                new Intent(this, SapinService.class).setAction(ORDER).putExtra("what", what),
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
    }

    private com.chaquo.python.PyObject python() {
        synchronized (SapinService.class) {
            if (!Python.isStarted()) {
                Python.start(new AndroidPlatform(getApplicationContext()));
            }
        }
        return Python.getInstance().getModule("sapin");
    }

    private void takeLocks() {
        PowerManager power = (PowerManager) getSystemService(Context.POWER_SERVICE);
        wakeLock = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "sapin:moteur");
        wakeLock.acquire();
        WifiManager wifi = (WifiManager) getApplicationContext()
                .getSystemService(Context.WIFI_SERVICE);
        wifiLock = wifi.createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "sapin:wifi");
        wifiLock.acquire();
        multicastLock = wifi.createMulticastLock("sapin:recherche");
        multicastLock.acquire();
    }

    private void showNotification() {
        Notification.Builder builder;
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationManager manager = getSystemService(NotificationManager.class);
            manager.createNotificationChannel(new NotificationChannel(
                    CHANNEL, "Sapin Studio", NotificationManager.IMPORTANCE_LOW));
            builder = new Notification.Builder(this, CHANNEL);
        } else {
            builder = new Notification.Builder(this);
        }
        PendingIntent open = PendingIntent.getActivity(this, 0,
                new Intent(this, MainActivity.class), PendingIntent.FLAG_IMMUTABLE);
        PendingIntent stop = PendingIntent.getService(this, 1,
                new Intent(this, SapinService.class).setAction(STOP),
                PendingIntent.FLAG_IMMUTABLE);
        RemoteViews buttons = new RemoteViews(getPackageName(), R.layout.notif);
        buttons.setOnClickPendingIntent(R.id.n_prev, order("prev", 2));
        buttons.setOnClickPendingIntent(R.id.n_next, order("next", 3));
        buttons.setOnClickPendingIntent(R.id.n_random, order("random", 4));
        buttons.setOnClickPendingIntent(R.id.n_stop, stop);
        Notification notification = builder
                .setSmallIcon(R.drawable.icone)
                .setContentTitle("Sapin Studio")
                .setContentText("Le sapin est piloté par ce téléphone")
                .setContentIntent(open)
                .setOngoing(true)
                .setStyle(new Notification.DecoratedCustomViewStyle())
                .setCustomContentView(buttons)
                .build();
        if (Build.VERSION.SDK_INT >= 29) {
            startForeground(1, notification,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE);
        } else {
            startForeground(1, notification);
        }
    }

    /** Rend la main à la guirlande puis ferme complètement l'application. */
    private void quit() {
        new Thread(() -> {
            try {
                if (Python.isStarted()) {
                    python().callAttr("stop");
                }
            } catch (Throwable e) {
                Log.e("SapinStudio", "Arrêt", e);
            }
            if (wakeLock != null && wakeLock.isHeld()) wakeLock.release();
            if (wifiLock != null && wifiLock.isHeld()) wifiLock.release();
            if (multicastLock != null && multicastLock.isHeld()) multicastLock.release();
            stopForeground(true);
            stopSelf();
            Process.killProcess(Process.myPid());
        }).start();
    }
}
