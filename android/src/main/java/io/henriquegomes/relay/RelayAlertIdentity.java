package io.henriquegomes.relay;

/** Stable Android notification and tap identity for one native inbox receipt. */
final class RelayAlertIdentity {
    private RelayAlertIdentity() {}

    static String forReceipt(String origin, long receipt) {
        return receipt > 0 ? "io.henriquegomes.relay.RECEIPT:" + receipt + ":" + origin : null;
    }
}
