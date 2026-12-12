package io.henriquegomes.relay;

import android.webkit.CookieManager;
import org.json.JSONObject;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import javax.net.ssl.HttpsURLConnection;

/** Only the existing revocable, host-bound device cookie is sent to Relay. */
final class RelayHttp {
    static final String INBOX = "/api/native/notifications";
    static final class Rejected extends IOException {
        final int code;
        Rejected(int code) { super("Relay returned HTTP " + code); this.code = code; }
    }

    private volatile HttpsURLConnection active;
    private volatile boolean cancelled;

    static boolean paired(String origin) {
        return !cookie(origin).isEmpty();
    }

    private static String cookie(String origin) {
        if (origin.isEmpty()) return "";
        String header = CookieManager.getInstance().getCookie(origin + INBOX);
        if (header != null) {
            for (String part : header.split(";")) {
                String value = part.trim();
                if (value.startsWith("relay_device=") && value.length() > 13) return value;
            }
        }
        return "";
    }

    JSONObject request(String origin, String method, String path, JSONObject body) throws Exception {
        if (!RelayOrigin.origin(origin).equals(origin) || !path.startsWith(INBOX)
                || !RelayOrigin.sameOrigin(origin, origin + path)) {
            throw new IOException("Invalid Relay notification endpoint.");
        }
        String credential = cookie(origin);
        if (credential.isEmpty()) throw new Rejected(401);
        HttpsURLConnection connection = (HttpsURLConnection) new URL(origin + path).openConnection();
        active = connection;
        try {
            if (cancelled) throw new IOException("Notification listener stopped.");
            connection.setInstanceFollowRedirects(false);
            connection.setConnectTimeout(10000);
            connection.setReadTimeout(35000);
            connection.setUseCaches(false);
            connection.setRequestMethod(method);
            connection.setRequestProperty("Accept", "application/json");
            connection.setRequestProperty("Cookie", credential);
            connection.setRequestProperty("Origin", origin);
            if (body != null) {
                byte[] bytes = body.toString().getBytes(StandardCharsets.UTF_8);
                connection.setDoOutput(true);
                connection.setRequestProperty("Content-Type", "application/json");
                connection.setFixedLengthStreamingMode(bytes.length);
                try (OutputStream output = connection.getOutputStream()) { output.write(bytes); }
            }
            int code = connection.getResponseCode();
            if (code != 200) throw new Rejected(code);
            try (InputStream input = connection.getInputStream();
                 ByteArrayOutputStream output = new ByteArrayOutputStream()) {
                byte[] buffer = new byte[4096];
                int size;
                while ((size = input.read(buffer)) != -1) {
                    if (output.size() + size > 65536) throw new IOException("Relay response too large.");
                    output.write(buffer, 0, size);
                }
                return new JSONObject(new String(output.toByteArray(), StandardCharsets.UTF_8));
            }
        } finally {
            active = null;
            connection.disconnect();
        }
    }

    void cancel() {
        cancelled = true;
        HttpsURLConnection connection = active;
        if (connection != null) connection.disconnect();
    }
}
