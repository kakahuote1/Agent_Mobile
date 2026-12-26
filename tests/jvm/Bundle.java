package android.os;
public class Bundle {
    public String value;
    public String getString(String key) { return key.equals("target") ? "fixture.notes" : null; }
    public void putCharSequence(String k, CharSequence text) { value = text.toString(); }
}
