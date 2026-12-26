// Compile only in tests. Use the exact production bridge loop and stream framing.
public final class Main {
    public static void main(String[] args) throws Exception {
        System.out.print(".");
        System.out.flush();
        new AgentMobileBridge() {
            @Override java.io.InputStream openDisplay() throws java.io.IOException {
                // Same little-endian header and RGBA layout as a modern shell capture.
                int w=1080,h=2200;
                byte[] frame=new byte[16+w*h*4];
                java.nio.ByteBuffer data=java.nio.ByteBuffer.wrap(frame).order(java.nio.ByteOrder.LITTLE_ENDIAN);
                data.putInt(w).putInt(h).putInt(Boolean.getBoolean("test.bad_format") ? 2 : 1).putInt(1);
                boolean texture=Boolean.getBoolean("test.texture");
                for(int y=0;y<h;y++) for(int x=0;x<w;x++) {
                    // Exercise multiple chunks with deterministic, hard-to-compress patches.
                    if (texture && (x & 63)<20) {
                        int rgb=(x+y*w)*0x6d2b79f5;
                        rgb=(rgb^(rgb>>>15))*0x45d9f3b;
                        data.putInt(rgb | 0xff000000);
                    } else data.put((byte)x).put((byte)y).put((byte)(x+y)).put((byte)255);
                }
                return new java.io.ByteArrayInputStream(frame);
            }
        }.testSession();
    }
}
