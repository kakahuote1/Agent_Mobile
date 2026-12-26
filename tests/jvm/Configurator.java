package com.android.uiautomator.core;
public class Configurator {
    public static Configurator getInstance() { return new Configurator(); }
    public Configurator setWaitForIdleTimeout(long ms) { return this; }
    public Configurator setWaitForSelectorTimeout(long ms) { return this; }
    public Configurator setActionAcknowledgmentTimeout(long ms) { return this; }
    public Configurator setScrollAcknowledgmentTimeout(long ms) { return this; }
}
