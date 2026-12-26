// Compile only in tests. Use the exact production bridge loop and stream framing.
public final class Main {
    public static void main(String[] args) throws Exception {
        System.out.print(".");
        System.out.flush();
        new AgentMobileBridge().testSession();
    }
}
