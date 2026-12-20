package fr.sapinstudio.app;

import android.app.PendingIntent;
import android.appwidget.AppWidgetManager;
import android.appwidget.AppWidgetProvider;
import android.content.Context;
import android.content.Intent;
import android.widget.RemoteViews;

/** Petit widget : allumer, éteindre, effet suivant. */
public class SapinWidget extends AppWidgetProvider {
    static final String ACTION = "fr.sapinstudio.app.WIDGET";

    @Override
    public void onUpdate(Context context, AppWidgetManager manager, int[] ids) {
        RemoteViews views = new RemoteViews(context.getPackageName(), R.layout.widget);
        views.setOnClickPendingIntent(R.id.w_on, press(context, "on", 11));
        views.setOnClickPendingIntent(R.id.w_off, press(context, "off", 12));
        views.setOnClickPendingIntent(R.id.w_next, press(context, "next", 13));
        manager.updateAppWidget(ids, views);
    }

    private static PendingIntent press(Context context, String what, int code) {
        Intent intent = new Intent(context, SapinWidget.class)
                .setAction(ACTION).putExtra("what", what);
        return PendingIntent.getBroadcast(context, code, intent,
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
    }

    @Override
    public void onReceive(final Context context, Intent intent) {
        if (ACTION.equals(intent.getAction())) {
            final PendingResult result = goAsync();
            final String what = intent.getStringExtra("what");
            final Context app = context.getApplicationContext();
            new Thread(() -> {
                try {
                    Remote.send(app, Remote.json(what == null ? "next" : what));
                } finally {
                    result.finish();
                }
            }).start();
            return;
        }
        super.onReceive(context, intent);
    }
}
