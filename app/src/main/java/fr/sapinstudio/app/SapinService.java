package fr.sapinstudio.app;

import android.app.ActivityManager;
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
    /** Avec STOP : le jeu vient de s'ouvrir, il ne faut pas le fermer. */
    static final String GAME = "game";
    static final String ORDER = "fr.sapinstudio.app.ORDER";
    private static final String CHANNEL = "sapin";

    private PowerManager.WakeLock wakeLock;
    private WifiManager.WifiLock wifiLock;
    private WifiManager.WifiLock fastLock;
    private WifiManager.MulticastLock multicastLock;
    private boolean started;

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && STOP.equals(intent.getAction())) {
            // depuis la notification : l'écran disparaît aussi des applis récentes
            for (ActivityManager.AppTask task : ((ActivityManager)
                    getSystemService(ACTIVITY_SERVICE)).getAppTasks()) {
                if (intent.getBooleanExtra(GAME, false) && isGame(task)) continue;
                task.finishAndRemoveTask();
            }
            quit();
            return START_NOT_STICKY;
        }
        if (intent != null && ORDER.equals(intent.getAction())) {
            // bouton de la notification : précédent, suivant ou ambiance au hasard
            final String what = intent.getStringExtra("what");
            final Context app = getApplicationContext();
            new Thread(() -> {
                Remote.send(app, Remote.json(what == null ? "next" : what));
                if (what != null && what.startsWith("spark")) Notif.refresh(app);
            }).start();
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
                // la couleur du bouton de la notification suit l'état du sapin
                // (plages horaires, minuteur…), même appli fermée
                final Context app = getApplicationContext();
                while (true) {
                    try {
                        Thread.sleep(10000);
                        boolean before = Remote.prefs(app).getBoolean("lit", false);
                        Remote.send(app, "{\"do\":\"spark_step\",\"delta\":0}");
                        if (before != Remote.prefs(app).getBoolean("lit", false)) {
                            Notif.refresh(app);
                        }
                    } catch (InterruptedException e) {
                        return;
                    } catch (RuntimeException ignored) {
                        // on réessaie au prochain tour
                    }
                }
            }).start();
        }
        return START_STICKY;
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
        if (Build.VERSION.SDK_INT >= 29) {
            // faible latence : agit écran allumé, appli au premier plan ;
            // l'autre verrou reste pour l'écran éteint
            fastLock = wifi.createWifiLock(WifiManager.WIFI_MODE_FULL_LOW_LATENCY, "sapin:direct");
            fastLock.acquire();
        }
        multicastLock = wifi.createMulticastLock("sapin:recherche");
        multicastLock.acquire();
    }

    private void showNotification() {
        Notification notification = Notif.build(this, false);
        if (Build.VERSION.SDK_INT >= 29) {
            startForeground(1, notification,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE);
        } else {
            startForeground(1, notification);
        }
    }

    /** Rend la main à la guirlande puis ferme complètement l'application. */
    private static boolean isGame(ActivityManager.AppTask task) {
        try {
            ActivityManager.RecentTaskInfo info = task.getTaskInfo();
            return info != null && info.baseIntent != null
                    && info.baseIntent.getComponent() != null
                    && JeuActivity.class.getName().equals(
                            info.baseIntent.getComponent().getClassName());
        } catch (RuntimeException e) {
            return true;        // tâche disparue entre-temps
        }
    }

    private void quit() {
        new Thread(() -> {
            // guirlande injoignable : on ferme quand même au bout de 6 secondes
            pause(6000);
            end();
        }).start();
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
            if (fastLock != null && fastLock.isHeld()) fastLock.release();
            if (multicastLock != null && multicastLock.isHeld()) multicastLock.release();
            pause(400);     // l'écran a le temps de se fermer
            end();
        }).start();
    }

    /** Service déclaré arrêté avant la fin, sinon Android le relancerait. */
    private void end() {
        stopForeground(true);
        stopSelf();
        ((NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE)).cancelAll();
        pause(100);
        Process.killProcess(Process.myPid());
    }

    static void pause(long ms) {
        try {
            Thread.sleep(ms);
        } catch (InterruptedException ignored) {
            // on continue
        }
    }
}
