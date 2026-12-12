package io.henriquegomes.relay;

import android.content.Context;
import android.content.SharedPreferences;

final class RelaySettings {
    static final String ORIGIN = "origin";
    static final String LISTEN = "listen";
    static final String STATUS = "status";
    private RelaySettings() {}
    static SharedPreferences get(Context context) {
        return context.getSharedPreferences("relay", Context.MODE_PRIVATE);
    }
    static String origin(Context context) { return get(context).getString(ORIGIN, ""); }
    static boolean enabled(Context context) { return get(context).getBoolean(LISTEN, false); }
    static void status(Context context, String value) {
        get(context).edit().putString(STATUS, value).apply();
    }
}
