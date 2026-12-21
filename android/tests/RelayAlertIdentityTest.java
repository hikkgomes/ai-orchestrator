package io.henriquegomes.relay;

public final class RelayAlertIdentityTest {
    private static void require(boolean passed, String label) {
        if (!passed) throw new AssertionError(label);
    }
    public static void main(String[] args) {
        String origin = "https://relay.example.test";
        String blocker = RelayAlertIdentity.forReceipt(origin, 41L);
        String approval = RelayAlertIdentity.forReceipt(origin, 42L);
        require(!blocker.equals(approval), "a new approval has its own identity");
        require(approval.equals(RelayAlertIdentity.forReceipt(origin, 42L)), "retry has the same identity");
        require(!approval.equals(RelayAlertIdentity.forReceipt("https://other.example.test", 42L)),
                "receipts on different servers do not collide");
        require(!approval.equals(RelayAlertIdentity.forReceipt(origin, 43L + (1L << 32))),
                "64-bit receipts are not folded to a colliding request code");
        require(RelayAlertIdentity.forReceipt(origin, 0L) == null, "local connection notice is not an inbox receipt");
        System.out.println("5 Relay alert identity assertions passed");
    }
}
