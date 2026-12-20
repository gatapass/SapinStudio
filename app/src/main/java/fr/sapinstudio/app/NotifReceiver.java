package fr.sapinstudio.app;

import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** Reçoit les appuis sur les boutons de la notification. */
public class NotifReceiver extends BroadcastReceiver {
    static final String ACTION = "fr.sapinstudio.app.NOTIF";

    static PendingIntent press(Context context, String what, int code) {
        Intent intent = new Intent(context, NotifReceiver.class)
                .setAction(ACTION).putExtra("what", what);
        return PendingIntent.getBroadcast(context, code, intent,
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
    }

    @Override
    public void onReceive(final Context context, Intent intent) {
        if (!ACTION.equals(intent.getAction())) {
            return;
        }
        final PendingResult result = goAsync();
        final String what = intent.getStringExtra("what");
        final Context app = context.getApplicationContext();
        new Thread(() -> {
            try {
                Remote.send(app, Remote.json(what == null ? "next" : what));
                Notif.refresh(app);
            } finally {
                result.finish();
            }
        }).start();
    }
}
