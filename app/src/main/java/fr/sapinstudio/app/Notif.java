package fr.sapinstudio.app;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Build;
import android.view.View;
import android.widget.RemoteViews;

/** La notification : effet précédent/suivant, ambiance au hasard, scintillement, ouvrir, arrêter. */
final class Notif {
    private Notif() {
    }

    static int spark(Context c) {
        return Remote.prefs(c).getInt("spark", 50);
    }

    static Notification build(Context c, boolean remote) {
        NotificationManager manager =
                (NotificationManager) c.getSystemService(Context.NOTIFICATION_SERVICE);
        Notification.Builder builder;
        if (Build.VERSION.SDK_INT >= 26) {
            String channel = remote ? "sapin_remote" : "sapin";
            manager.createNotificationChannel(new NotificationChannel(channel,
                    remote ? "Télécommande Sapin Studio" : "Sapin Studio",
                    NotificationManager.IMPORTANCE_LOW));
            builder = new Notification.Builder(c, channel);
        } else {
            builder = new Notification.Builder(c);
        }
        PendingIntent open = PendingIntent.getActivity(c, 0,
                new Intent(c, MainActivity.class), PendingIntent.FLAG_IMMUTABLE);
        // le bouton rouge allume ou éteint le sapin ; l'appli reste ouverte (plages horaires)
        PendingIntent stop = NotifReceiver.press(c, "toggle", 24);
        String sparkText = "✨ " + spark(c) + " %";
        boolean lit = Remote.prefs(c).getBoolean("lit", false);
        int stopBg = lit ? R.drawable.btn_on_bg : R.drawable.btn_stop_bg;

        // vue réduite : une seule ligne de boutons
        RemoteViews small = new RemoteViews(c.getPackageName(), R.layout.notif_small);
        small.setOnClickPendingIntent(R.id.n_prev, NotifReceiver.press(c, "prev", 21));
        small.setOnClickPendingIntent(R.id.n_next, NotifReceiver.press(c, "next", 22));
        small.setOnClickPendingIntent(R.id.n_random, NotifReceiver.press(c, "random", 23));
        small.setOnClickPendingIntent(R.id.n_open, open);
        small.setOnClickPendingIntent(R.id.n_stop, stop);
        small.setInt(R.id.n_stop, "setBackgroundResource", stopBg);

        // vue dépliée : trois lignes, puis la fermeture complète
        RemoteViews big = new RemoteViews(c.getPackageName(), R.layout.notif);
        big.setOnClickPendingIntent(R.id.n_prev, NotifReceiver.press(c, "prev", 21));
        big.setOnClickPendingIntent(R.id.n_next, NotifReceiver.press(c, "next", 22));
        big.setOnClickPendingIntent(R.id.n_random, NotifReceiver.press(c, "random", 23));
        big.setOnClickPendingIntent(R.id.n_open, open);
        big.setOnClickPendingIntent(R.id.n_minus, NotifReceiver.press(c, "spark_down", 25));
        big.setOnClickPendingIntent(R.id.n_plus, NotifReceiver.press(c, "spark_up", 26));
        big.setTextViewText(R.id.n_spark, sparkText);
        big.setOnClickPendingIntent(R.id.n_stop, stop);
        big.setInt(R.id.n_stop, "setBackgroundResource", stopBg);
        big.setTextViewText(R.id.n_stop, lit ? "● Allumé : toucher pour éteindre"
                : "Éteint : toucher pour allumer");
        if (remote) {
            big.setViewVisibility(R.id.n_quit, View.GONE);
        } else {
            big.setOnClickPendingIntent(R.id.n_quit, PendingIntent.getService(c, 27,
                    new Intent(c, SapinService.class).setAction(SapinService.STOP),
                    PendingIntent.FLAG_IMMUTABLE));
        }

        return builder
                .setSmallIcon(R.drawable.icone)
                .setContentTitle("Sapin Studio")
                .setContentText(remote ? "Télécommande" : "Le sapin est piloté par ce téléphone")
                .setContentIntent(open)
                .setOngoing(true)
                .setStyle(new Notification.DecoratedCustomViewStyle())
                .setCustomContentView(small)
                .setCustomBigContentView(big)
                .build();
    }

    /** Remet la notification à jour (valeur du scintillement). */
    static void refresh(Context c) {
        if (Build.VERSION.SDK_INT >= 33 && c.checkSelfPermission(
                Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            return;
        }
        boolean remote = Remote.on(c);
        NotificationManager manager =
                (NotificationManager) c.getSystemService(Context.NOTIFICATION_SERVICE);
        manager.notify(remote ? 2 : 1, build(c, remote));
    }
}
