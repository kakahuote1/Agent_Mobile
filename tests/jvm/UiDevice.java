package com.android.uiautomator.core;
import android.view.accessibility.AccessibilityNodeInfo;
public class UiDevice {
    private String pkg="fixture.notes";
    private UiDevice getAutomatorBridge() {
        if (!Boolean.getBoolean("test.active")) throw new UnsupportedOperationException();
        return this;
    }
    public AccessibilityNodeInfo getRootInActiveWindow() {
        return pkg.equals("fixture.notes") ? AccessibilityNodeInfo.ROOT : null;
    }
    public int getRotation() { return 0; }
    public String getCurrentPackageName() { return pkg; }
    public int getDisplayWidth() { return 1080; }
    public int getDisplayHeight() { return 2200; }
    public int getDisplayRotation() { return 0; }
    public boolean click(int x, int y) { return true; }
    public boolean swipe(int x, int y, int x2, int y2, int steps) { return true; }
    public boolean pressBack() { pkg="unrelated.package"; return true; }
    public boolean pressDelete() {
        AccessibilityNodeInfo field=AccessibilityNodeInfo.EDITOR;
        field.text=field.text.substring(0,field.text.length()-1);
        AccessibilityNodeInfo.SAVE.text="已编辑";
        return true;
    }
}
