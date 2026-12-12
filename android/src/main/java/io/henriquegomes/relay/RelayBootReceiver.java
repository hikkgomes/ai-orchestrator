package io.henriquegomes.relay;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

public final class RelayBootReceiver extends BroadcastReceiver {
    @Override public void onReceive(Context context, Intent intent) {
        if (!Intent.ACTION_BOOT_COMPLETED.equals(intent.getAction()) || !RelaySettings.enabled(context)) return;
        RelayAlertService.channels(context);
        if (RelayAlertService.permitted(context)) {
            try { RelayAlertService.start(context); }
            catch (RuntimeException error) { RelaySettings.status(context, "Open Relay to reconnect alerts."); }
        }
    }
}
