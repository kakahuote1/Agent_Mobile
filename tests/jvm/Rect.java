package android.graphics;
public class Rect {
    public int left=20, top=10, right=450, bottom=80;
    public int centerX() { return 235; }
    public int centerY() { return 45; }
    public String flattenToString() { return "20 10 450 80"; }
    public boolean intersect(int l, int t, int r, int b) { return true; }
}
