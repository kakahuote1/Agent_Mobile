package com.android.uiautomator.testrunner;
import com.android.uiautomator.core.UiDevice;
public class UiAutomatorTestCase {
    private final UiDevice device = new UiDevice();
    public UiDevice getUiDevice() { return device; }
    public android.os.Bundle getParams() { return new android.os.Bundle(); }
}
