package io.henriquegomes.relay;

import java.net.URI;
import java.net.URISyntaxException;
import java.util.Locale;

/** The native client never sends a pairing cookie to another origin. */
final class RelayOrigin {
    private RelayOrigin() {}

    static URI parse(String value) {
        try {
            URI uri = new URI(value);
            if (!"https".equalsIgnoreCase(uri.getScheme()) || uri.getHost() == null
                    || uri.getRawUserInfo() != null || uri.getPort() == 0 || uri.getPort() > 65535) {
                throw new IllegalArgumentException("Use an HTTPS Relay address.");
            }
            return uri;
        } catch (URISyntaxException error) {
            throw new IllegalArgumentException("Enter a valid HTTPS Relay address.");
        }
    }

    static String origin(String value) {
        URI uri = parse(value);
        String host = uri.getHost().toLowerCase(Locale.ROOT);
        int port = uri.getPort();
        return "https://" + host + (port == -1 || port == 443 ? "" : ":" + port);
    }

    static String pairingAddress(String value) {
        URI uri = parse(value.trim());
        String path = uri.getRawPath();
        String fragment = uri.getRawFragment();
        if ((path != null && !path.isEmpty() && !"/".equals(path)) || uri.getRawQuery() != null
                || (fragment != null && !fragment.matches("pair=[A-Fa-f0-9]{4}(?:-[A-Fa-f0-9]{4}){3}"))) {
            throw new IllegalArgumentException("Enter the Relay server address or its one-time pairing link.");
        }
        return origin(value.trim()) + "/" + (fragment == null ? "" : "#" + fragment);
    }

    static boolean sameOrigin(String expected, String url) {
        try {
            return expected.equals(origin(url));
        } catch (IllegalArgumentException error) {
            return false;
        }
    }

    static String alertPath(String path) {
        // Only the existing same-origin workspace deep-link format is allowed.
        if ("/".equals(path)) return path;
        if (path != null && path.length() <= 2048
                && path.matches("/#node=[A-Za-z0-9_%+.-]+&conversation=[A-Za-z0-9_%+.-]*&task=[A-Za-z0-9_%+.-]*")) {
            return path;
        }
        return "/";
    }
}
