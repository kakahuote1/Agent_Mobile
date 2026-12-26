package com.android.uiautomator.core;
import android.view.accessibility.AccessibilityNodeInfo;
public class UiObject {
    public UiObject(UiSelector selector) {}
    protected AccessibilityNodeInfo findAccessibilityNodeInfo(long ms) {
        return AccessibilityNodeInfo.EDITOR;
    }
}
