package io.henriquegomes.relay;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;
import org.json.JSONArray;
import org.json.JSONObject;

/** Explicitly enabled foreground listener with a durable, acknowledged server inbox. */
public final class RelayAlertService extends Service {
    static final String ALERTS = "relay_alerts";
    static final String CONNECTION = "relay_connection";
    static final String PAUSE = "io.henriquegomes.relay.PAUSE_ALERTS";
    static final String OPEN = "io.henriquegomes.relay.OPEN_ALERT";
    private static final int SERVICE_ID = 101;
    private static final int ALERT_ID = 102;
    private volatile boolean stopping;
    private Thread worker;
    private String workerOrigin;
    private RelayHttp http;

    static void channels(Context context) {
        NotificationManager manager = context.getSystemService(NotificationManager.class);
        NotificationChannel alerts = new NotificationChannel(ALERTS, "Relay alerts", NotificationManager.IMPORTANCE_HIGH);
        alerts.setDescription("Task completions, replies, approvals and blockers");
        alerts.setLockscreenVisibility(Notification.VISIBILITY_PRIVATE);
        NotificationChannel connection = new NotificationChannel(CONNECTION, "Relay connection", NotificationManager.IMPORTANCE_LOW);
        connection.setDescription("Background listener status");
        connection.setShowBadge(false);
        manager.createNotificationChannel(alerts);
        manager.createNotificationChannel(connection);
    }

    static boolean permitted(Context context) {
        NotificationManager manager = context.getSystemService(NotificationManager.class);
        if (Build.VERSION.SDK_INT >= 33 && context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) return false;
        NotificationChannel channel = manager.getNotificationChannel(ALERTS);
        return manager.areNotificationsEnabled() && channel != null
                && channel.getImportance() != NotificationManager.IMPORTANCE_NONE;
    }

    static void start(Context context) {
        context.startForegroundService(new Intent(context, RelayAlertService.class));
    }

    static void pause(Context context) {
        RelaySettings.get(context).edit().putBoolean(RelaySettings.LISTEN, false)
                .putString(RelaySettings.STATUS, "Paused. Unread alerts are saved on Relay.").apply();
        context.stopService(new Intent(context, RelayAlertService.class));
    }

    private PendingIntent open(String origin, String path, String identity) {
        Intent intent = new Intent(this, RelayActivity.class).setAction(OPEN)
                .putExtra("origin", origin).putExtra("path", RelayOrigin.alertPath(path))
                .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        // Intent extras do not distinguish PendingIntents. Keep each tap target independent.
        if (identity != null) intent.addCategory(identity);
        return PendingIntent.getActivity(this, 0, intent,
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
    }

    private Notification connection(String detail) {
        Intent pause = new Intent(this, RelayAlertService.class).setAction(PAUSE);
        PendingIntent stop = PendingIntent.getService(this, 1, pause,
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        return new Notification.Builder(this, CONNECTION)
                .setSmallIcon(R.drawable.relay_notification).setContentTitle("Relay alerts")
                .setContentText(detail).setStyle(new Notification.BigTextStyle().bigText(detail))
                .setContentIntent(open(RelaySettings.origin(this), "/", null))
                .setOngoing(true).setOnlyAlertOnce(true)
                .addAction(new Notification.Action.Builder(null, "Pause", stop).build()).build();
    }

    @Override public void onCreate() {
        super.onCreate();
        channels(this);
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        String currentOrigin = RelaySettings.origin(this);
        Notification notice = connection(worker == null ? "Connecting to your Relay server…" :
                RelaySettings.get(this).getString(RelaySettings.STATUS, "Connected. Waiting for task alerts."));
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(SERVICE_ID, notice, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
        } else startForeground(SERVICE_ID, notice);
        if (intent != null && PAUSE.equals(intent.getAction())) {
            pause(this);
            stopSelf();
            return START_NOT_STICKY;
        }
        if (!RelaySettings.enabled(this) || currentOrigin.isEmpty() || !permitted(this)) {
            RelaySettings.status(this, "Open Relay to enable native alerts.");
            stopSelf();
            return START_NOT_STICKY;
        }
        if (worker != null && (!worker.isAlive() || !currentOrigin.equals(workerOrigin))) {
            if (http != null) http.cancel();
            worker.interrupt();
            worker = null;
            workerOrigin = null;
        }
        if (worker == null) {
            http = new RelayHttp();
            workerOrigin = currentOrigin;
            worker = new Thread(() -> listen(currentOrigin), "Relay alerts");
            worker.start();
        }
        return START_STICKY;
    }

    private boolean running(String origin) {
        return !stopping && RelaySettings.enabled(this) && origin.equals(RelaySettings.origin(this));
    }

    private void state(String value) {
        if (stopping) return;
        RelaySettings.status(this, value);
        getSystemService(NotificationManager.class).notify(SERVICE_ID, connection(value));
    }

    private void listen(String origin) {
        long backoff = 1000;
        boolean registered = false;
        try {
            while (running(origin)) {
                if (!permitted(this)) {
                    RelaySettings.status(this, "Allow Relay notifications in Android settings.");
                    break;
                }
                try {
                    if (!registered) {
                        http.request(origin, "POST", RelayHttp.INBOX, new JSONObject());
                        registered = true;
                        state("Connected. Waiting for task alerts.");
                    }
                    JSONObject batch = http.request(origin, "GET", RelayHttp.INBOX + "?wait=25", null);
                    JSONArray messages = batch.getJSONArray("notifications");
                    JSONArray receipts = new JSONArray();
                    for (int i = 0; i < messages.length() && running(origin) && permitted(this); i++) {
                        JSONObject message = messages.getJSONObject(i);
                        long id = message.getLong("id");
                        if (show(origin, message.getJSONObject("alert"), id)) receipts.put(id);
                    }
                    if (receipts.length() > 0 && running(origin) && permitted(this)) {
                        http.request(origin, "POST", RelayHttp.INBOX + "/ack",
                                new JSONObject().put("ids", receipts));
                    }
                    if (backoff != 1000) state("Connected. Waiting for task alerts.");
                    backoff = 1000;
                } catch (RelayHttp.Rejected error) {
                    if (error.code == 401 || error.code == 403 || error.code == 409) {
                        if (running(origin)) {
                            RelaySettings.get(this).edit().putBoolean(RelaySettings.LISTEN, false)
                                    .putString(RelaySettings.STATUS, "Pair Relay again and enable alerts.").apply();
                            show(origin, new JSONObject().put("title", "Relay connection needs attention")
                                    .put("body", "Open Relay to reconnect your device.")
                                    .put("tag", "relay-auth").put("url", "/"), 0);
                        }
                        break;
                    }
                    if (!running(origin)) break;
                    registered = false;
                    state("Server unavailable. Retrying automatically.");
                    Thread.sleep(backoff);
                    backoff = Math.min(60000, backoff * 2);
                } catch (Exception error) {
                    if (!running(origin)) break;
                    registered = false;
                    state("Connection unavailable. Retrying automatically.");
                    Thread.sleep(backoff);
                    backoff = Math.min(60000, backoff * 2);
                }
            }
        } catch (InterruptedException ignored) {
            Thread.currentThread().interrupt();
        } catch (Exception error) {
            RelaySettings.status(this, "Open Relay to reconnect alerts.");
        } finally {
            if (!stopping) stopSelf();
        }
    }

    private boolean show(String origin, JSONObject alert, long receipt) {
        if (!permitted(this)) return false;
        // The server tag groups updates by task. Only a retry of the same native receipt
        // should replace an existing notification; a new approval must alert separately.
        String identity = RelayAlertIdentity.forReceipt(origin, receipt);
        String tag = identity != null ? identity : alert.optString("tag", "relay:" + receipt);
        String title = alert.optString("title", "Relay");
        String body = alert.optString("body", "Open Relay to continue.");
        Notification notice = new Notification.Builder(this, ALERTS)
                .setSmallIcon(R.drawable.relay_notification)
                .setContentTitle(title).setContentText(body)
                .setStyle(new Notification.BigTextStyle().bigText(body))
                .setContentIntent(open(origin, alert.optString("url", "/"), identity != null ? identity : tag))
                .setAutoCancel(true).setOnlyAlertOnce(true).setVisibility(Notification.VISIBILITY_PRIVATE)
                .setCategory(Notification.CATEGORY_STATUS).build();
        getSystemService(NotificationManager.class).notify(tag, ALERT_ID, notice);
        return true;
    }

    @Override public void onDestroy() {
        stopping = true;
        if (http != null) http.cancel();
        if (worker != null) worker.interrupt();
        stopForeground(STOP_FOREGROUND_REMOVE);
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) { return null; }
}
