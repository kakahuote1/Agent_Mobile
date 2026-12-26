package android.view.accessibility;
import android.graphics.Rect;
import android.os.Bundle;

// A two-control activity. Tapping Save changes window. Long-press simulates a password form.
public class AccessibilityNodeInfo {
    public static final String ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE="value";
    public static final int ACTION_SCROLL_FORWARD=4096, ACTION_SCROLL_BACKWARD=8192;
    public static final int ACTION_CLICK=16, ACTION_LONG_CLICK=32, ACTION_SET_TEXT=2097152;
    public static final AccessibilityNodeInfo ROOT=new AccessibilityNodeInfo();
    public static final AccessibilityNodeInfo EDITOR=new AccessibilityNodeInfo();
    public static final AccessibilityNodeInfo SAVE=new AccessibilityNodeInfo();
    static { SAVE.text="保存"; }
    private static boolean password;
    private static int window=1;
    public String text="";
    public String getPackageName() { return "fixture.notes"; }
    public String getClassName() { return this==EDITOR ? "android.widget.EditText" : "android.widget.Button"; }
    public String getViewIdResourceName() { return this==ROOT ? "" : "fixture.notes:id/"+(this==EDITOR?"body":"save"); }
    public String getText() { return text; }
    public CharSequence getContentDescription() { return null; }
    public void getBoundsInScreen(Rect b) {}
    public boolean isVisibleToUser() { return true; }
    public boolean isPassword() { return password && this==EDITOR; }
    public boolean isClickable() { return this==SAVE; }
    public boolean isLongClickable() { return this==SAVE; }
    public boolean isScrollable() { return this==SAVE && Boolean.getBoolean("test.scroll"); }
    public boolean isEditable() { return this==EDITOR; }
    public Bundle getExtras() { return new Bundle(); }
    public boolean isFocused() { return this==EDITOR; }
    public boolean isEnabled() { return true; }
    public boolean isChecked() { return false; }
    public boolean isSelected() { return false; }
    public boolean refresh() { return true; }
    public int getWindowId() { return window; }
    public int getTextSelectionStart() { return text.length(); }
    public int getTextSelectionEnd() { return text.length(); }
    public int getChildCount() { return this==ROOT ? 2 : 0; }
    public AccessibilityNodeInfo getChild(int i) { return i==0 ? EDITOR : SAVE; }
    public AccessibilityNodeInfo getParent() { return this==ROOT ? null : ROOT; }
    public boolean performAction(int action, Bundle args) {
        if (action!=ACTION_SET_TEXT || this!=EDITOR) return false;
        text=args.value;
        return true;
    }
    public boolean performAction(int action) {
        if ((action==ACTION_SCROLL_FORWARD || action==ACTION_SCROLL_BACKWARD) && isScrollable()) {
            text=action==ACTION_SCROLL_FORWARD ? "下一屏" : "上一屏";
            return true;
        }
        if (action==ACTION_CLICK) { text="已保存"; window++; }
        if (action==ACTION_LONG_CLICK) password=true;
        return this==SAVE;
    }
}
