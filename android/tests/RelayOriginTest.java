package io.henriquegomes.relay;

public final class RelayOriginTest {
    private static void equal(String expected, String actual) {
        if (!expected.equals(actual)) throw new AssertionError(expected + " != " + actual);
    }

    private static void rejected(String value) {
        try {
            RelayOrigin.pairingAddress(value);
            throw new AssertionError("Accepted invalid address: " + value);
        } catch (IllegalArgumentException expected) { }
    }

    public static void main(String[] args) {
        equal("https://relay.example/", RelayOrigin.pairingAddress("https://RELAY.example:443"));
        equal("https://relay.example/#pair=ABCD-1234-EF12-4567",
                RelayOrigin.pairingAddress("https://relay.example/#pair=ABCD-1234-EF12-4567"));
        equal("https://relay.example:8443/", RelayOrigin.pairingAddress("https://relay.example:8443"));
        for (String invalid : new String[]{"http://relay.example", "https://relay.example@evil.example",
                "https://relay.example/other", "https://relay.example/?key=secret", "https://relay.example/#bad",
                "https://relay.example:0", "https://relay.example:65536", "javascript:alert(1)"}) rejected(invalid);
        if (!RelayOrigin.sameOrigin("https://relay.example", "https://relay.example:443/api/client"))
            throw new AssertionError("Same origin refused");
        if (RelayOrigin.sameOrigin("https://relay.example", "https://relay.example.evil.example/api/client")
                || RelayOrigin.sameOrigin("https://relay.example", "https://relay.example:8443/api/client")
                || RelayOrigin.sameOrigin("https://relay.example", "https://relay.example@evil.example/"))
            throw new AssertionError("Cross-origin address accepted");
        equal("/#node=local&conversation=c&task=t", RelayOrigin.alertPath("/#node=local&conversation=c&task=t"));
        equal("/", RelayOrigin.alertPath("//evil.example/"));
        equal("/", RelayOrigin.alertPath("https://evil.example/"));
        equal("/", RelayOrigin.alertPath("/#pair=ABCD-1234-EF12-4567"));
        System.out.println("Android origin/deep-link tests passed.");
    }
}
