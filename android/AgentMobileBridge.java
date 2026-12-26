import android.graphics.Rect;
import android.os.Bundle;
import android.os.SystemClock;
import android.view.accessibility.AccessibilityNodeInfo;
import com.android.uiautomator.core.Configurator;
import com.android.uiautomator.core.UiObject;
import com.android.uiautomator.core.UiSelector;
import com.android.uiautomator.testrunner.UiAutomatorTestCase;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import org.json.*;

/** One process per authorised session, reachable solely over the adb shell's stdin/stdout. */
@SuppressWarnings("deprecation")
public class AgentMobileBridge extends UiAutomatorTestCase {
    private String allowed;
    private int width, height, seen;
    private boolean truncated, sensitive, web;
    private final Map<String,AccessibilityNodeInfo> handles = new HashMap<>();
    private static final int LIMIT = 500;
    private static final class Finder extends UiObject {
        Finder(String pkg) { super(new UiSelector().packageName(pkg)); }
        AccessibilityNodeInfo first() { return findAccessibilityNodeInfo(300); }
    }
    private static String str(CharSequence v) { return v == null ? "" : v.toString(); }
    private static String preview(String s, int size) {
        if (s.length()<=size) return s;
        return s.substring(0,s.offsetByCodePoints(0,Math.min(size,s.codePointCount(0,s.length()))));
    }
    private static void check(boolean ok, String reason) {
        if (!ok) throw new IllegalStateException(reason);
    }
    // Legacy runners may expose their existing active-window reader. Resolve once.
    // If unavailable, keep using UiDevice and UiSelector with their idle wait.
    private Object runner;
    private java.lang.reflect.Method activeRoot, readRotation;

    private int rotation() {
        if (readRotation != null) {
            try {
                return (Integer) readRotation.invoke(runner);
            } catch (ReflectiveOperationException | RuntimeException ignored) {
                readRotation = null;
            }
        }
        return getUiDevice().getDisplayRotation();
    }

    private void initReader() {
        try {
            java.lang.reflect.Method provider = getUiDevice().getClass().getDeclaredMethod("getAutomatorBridge");
            provider.setAccessible(true);
            Object bridge = provider.invoke(getUiDevice());
            java.lang.reflect.Method read = bridge.getClass().getMethod("getRootInActiveWindow");
            if (AccessibilityNodeInfo.class.isAssignableFrom(read.getReturnType())) {
                runner = bridge;
                readRotation = bridge.getClass().getMethod("getRotation");
                activeRoot = read;
            }
        } catch (ReflectiveOperationException | RuntimeException ignored) {
            activeRoot = null;
        }
    }

    private AccessibilityNodeInfo active() {
        if (activeRoot == null) return null;
        try {
            AccessibilityNodeInfo root = (AccessibilityNodeInfo) activeRoot.invoke(runner);
            if (root == null) return null;
            check(allowed.equals(str(root.getPackageName())), "foreground_changed");
            return root;
        } catch (ReflectiveOperationException | SecurityException ignored) {
            activeRoot = null;
            return null;
        }
    }

    private int currentWindow;
    private void checkPackage() {
        check(allowed.equals(getUiDevice().getCurrentPackageName()), "foreground_changed");
    }
    private void guard() {
        AccessibilityNodeInfo root = active();
        if (root != null) {
            check(root.getWindowId() == currentWindow, "window_changed");
        } else {
            checkPackage();
        }
    }
    private void visit(AccessibilityNodeInfo n, String path, int depth, JSONArray out) throws Exception {
        if (n == null || !allowed.equals(str(n.getPackageName()))) return;
        if (++seen > LIMIT || depth > 45) { truncated = true; return; }
        Rect b = new Rect();
        n.getBoundsInScreen(b);
        boolean visible = n.isVisibleToUser() && b.intersect(0, 0, width, height);
        boolean secret = n.isPassword();
        if (secret) sensitive = true;
        String role = str(n.getClassName());
        if (visible && role.endsWith("WebView")) web=true;
        String id = str(n.getViewIdResourceName());
        String label = secret ? "" : str(n.getText());
        String desc = secret ? "" : str(n.getContentDescription());
        if (visible && !secret && (n.isClickable() || n.isEditable() || n.isScrollable() ||
                !label.isEmpty() || !desc.isEmpty() || !id.isEmpty())) {
            String signature = Arrays.asList(n.getWindowId(), path, role, id, label, desc, b.flattenToString(),
                    n.isEnabled(), n.isChecked(), n.isSelected(), n.isClickable(), n.isEditable()).toString();
            String key = path + "-" + Integer.toHexString(signature.hashCode());
            handles.put(key, n);
            // Keep the device-side target map for every action. Only observations
            // and whole-page guards need a wire representation of the nodes.
            if (out!=null) {
                int length=label.codePointCount(0,label.length());
                int flags=(n.isClickable()?1:0) | (n.isEditable()?2:0) | (n.isEnabled()?0:4)
                    | (n.isLongClickable()?8:0) | (n.isSelected() || n.isChecked()?16:0)
                    | (n.isFocused()?32:0) | (n.isScrollable()?64:0)
                    | (length>240?128:0) | (desc.codePointCount(0,desc.length())>160?256:0);
                out.put(new JSONArray().put(key).put(role.substring(role.lastIndexOf('.')+1))
                    .put(preview(label,240)).put(preview(desc,160)).put(id).put(length).put(flags)
                    .put(new JSONArray().put(b.left).put(b.top).put(b.right).put(b.bottom)));
            }
        }
        if (secret) return;
        for (int i=0; i<n.getChildCount(); i++) {
            if (seen>=LIMIT) {truncated=true; break;}
            visit(n.getChild(i), path+"."+i, depth+1, out);
        }
    }
    private String previousRows;
    private int revision;
    private boolean previousTruncated;
    private JSONObject snapshot(boolean observe, boolean stamped) throws Exception {
        handles.clear();
        seen=0; sensitive=false; truncated=false; web=false;
        width=getUiDevice().getDisplayWidth(); height=getUiDevice().getDisplayHeight();
        AccessibilityNodeInfo root = active();
        if (root == null) {
            root = new Finder(allowed).first();
            checkPackage();
        }
        check(root!=null, "no_app_window");
        currentWindow = root.getWindowId();
        guard();
        for (int i=0;i<45;i++) {
            AccessibilityNodeInfo p=root.getParent();
            if (p==null || !allowed.equals(str(p.getPackageName()))) break;
            root=p;
        }
        JSONArray rows = (observe || stamped) ? new JSONArray() : null;
        visit(root,"r",0,rows);
        guard();
        JSONObject page=new JSONObject();
        if (rows!=null) {
            String encoded=rows.toString();
            check(encoded!=null,"serialization_failed");
            page.put("stamp",encoded.hashCode());
            if (observe) {
                if (encoded.equals(previousRows)) page.put("unchanged",true);
                else {
                    page.put("packed",rows);
                    revision++;
                }
                if (previousTruncated!=truncated) revision++;
                previousTruncated=truncated;
                page.put("revision",revision);
                previousRows=encoded;
            }
        }
        return page.put("package",allowed).put("width",width).put("height",height)
            .put("reader",activeRoot==null ? "selector" : "active")
            .put("webview",web)
            .put("window",root.getWindowId())
            .put("rotation",rotation())
            .put("sensitive",sensitive).put("truncated",truncated);
    }
    private void point(int x, int y) { check(x>=0 && x<width && y>=0 && y<height, "off_screen"); }
    // Keep the same shell identity and display policy as adb exec-out screencap.
    // Pixel data stays in memory. Only the requested rectangle crosses the pipe.
    InputStream openDisplay() throws IOException {
        final Process child=new ProcessBuilder("/system/bin/screencap").start();
        final Timer watchdog=new Timer(true);
        watchdog.schedule(new TimerTask() {
            @Override public void run() {child.destroy();}
        },4000);
        return new FilterInputStream(child.getInputStream()) {
            @Override public void close() throws IOException {
                watchdog.cancel();
                try {super.close();} finally {
                    child.destroy();
                    child.getOutputStream().close();
                    child.getErrorStream().close();
                }
            }
        };
    }

    private static int le(DataInputStream in) throws IOException {
        return Integer.reverseBytes(in.readInt());
    }

    private FrameBuffer readRegion(int left,int top,int right,int bottom) throws IOException {
        if (width>16384 || height>16384 || (long)width*height>24000000
            || (long)(right-left)*(bottom-top)>4500000) return null;
        try (DataInputStream in=new DataInputStream(new BufferedInputStream(openDisplay(),65536))) {
            int w=le(in), h=le(in), format=le(in), space=le(in);
            if (w!=width || h!=height || format!=1 || (space!=0 && space!=1)) return null;
            // Validate the complete row stride and final length before publishing.
            byte[] row=new byte[4*w];
            // Filter RGBA scanlines. The host wraps the compressed stream in
            // the PNG envelope directly, with no second deflate pass.
            int stride=(right-left)*4;
            byte[] scan=new byte[1+stride];
            byte[] previous=new byte[stride];
            FrameBuffer bytes=new FrameBuffer();
            java.util.zip.Deflater codec=new java.util.zip.Deflater((long)stride*(bottom-top)>3200000 ? 6 : 1);
            try (java.util.zip.DeflaterOutputStream out=
                     new java.util.zip.DeflaterOutputStream(bytes,codec,32768)) {
                for (int y=0;y<h;y++) {
                    in.readFully(row);
                    if (y>=top && y<bottom) {
                        int offset=left*4;
                        // Estimate vertical vs horizontal prediction error on a
                        // sparse sample. Favour Up for repeated UI backgrounds.
                        int above=0,adjacent=0;
                        for(int i=4;i<stride;i+=93) {
                            int v=row[offset+i];
                            if (v!=previous[i]) above++;
                            if (v!=row[offset+i-4]) adjacent++;
                        }
                        if (y>top && above<=adjacent) {
                            scan[0]=2;
                            for (int i=0;i<stride;i++)
                                scan[i+1]=(byte)(row[offset+i]-previous[i]);
                        } else {
                            scan[0]=1;
                            System.arraycopy(row,offset,scan,1,4);
                            for(int i=4;i<stride;i++)
                                scan[i+1]=(byte)(row[offset+i]-row[offset+i-4]);
                        }
                        System.arraycopy(row,offset,previous,0,stride);
                        out.write(scan);
                    }
                    if (bytes.size()>12000000) return null;
                }
                if (in.read()!=-1) return null;
            } finally {codec.end();}
            if (bytes.size()>12000000) return null;
            return bytes;
        }
    }

    private FrameBuffer capture(JSONObject q) throws Exception {
        int l=q.getInt("left"),t=q.getInt("top"),r=q.getInt("right"),b=q.getInt("bottom");
        check(!sensitive,"password_screen");
        check(q.getInt("window")==currentWindow,"window_changed");
        check(width==q.getInt("width") && height==q.getInt("height")
            && q.getInt("rotation")==rotation(),"layout_changed");
        check(l>=0 && t>=0 && r<=width && b<=height && r>l && b>t,"invalid_region");
        guard();
        FrameBuffer data;
        try {data=readRegion(l,t,r,b);}
        catch (IOException | SecurityException e) {data=null;}
        guard();
        check(q.getInt("rotation")==rotation(),"layout_changed");
        return data;
    }

    private JSONObject handle(JSONObject q) throws Exception {
        String op=q.getString("op");
        boolean trace=q.optBoolean("trace",false);
        long start=trace ? System.nanoTime() : 0L;
        int afterMs=q.optInt("afterMs",-1);
        check(afterMs>=-1 && afterMs<=1200,"invalid_delay");
        boolean conditional=q.has("requireRevision");
        JSONObject now=snapshot("observe".equals(op) || conditional,q.has("stamp"));
        if ("observe".equals(op)) return now;
        check(!sensitive, "password_screen");
        // Revision comes from exact row equality. Reject before performing any input.
        if (conditional && (truncated || revision!=q.getInt("requireRevision") || !now.optBoolean("unchanged"))) {
            return new JSONObject().put("sent",false).put("precheck",now);
        }
        check(now.getInt("rotation")==q.getInt("rotation") && width==q.getInt("width")
                && height==q.getInt("height"),"layout_changed");
        check(now.getInt("window")==q.getInt("window"),"window_changed");
        if (q.has("stamp")) check(q.getInt("stamp")==now.getInt("stamp"),"view_changed");
        String anchor=q.optString("anchor","");
        if (!anchor.isEmpty()) check(handles.containsKey(anchor),"guard_changed");
        String within=q.optString("within","");
        if (!within.isEmpty()) check(handles.containsKey(within),"context_changed");
        AccessibilityNodeInfo node=handles.get(q.optString("key",""));
        if (q.has("key")) {
            check(node!=null && node.isVisibleToUser() && !node.isPassword(),"target_changed");
            if (!op.equals("read")) check(node.isEnabled(),"disabled_control");
        }
        JSONObject result=new JSONObject();
        guard();
        long dispatch=trace ? System.nanoTime() : 0L;
        switch (op) {
            case "dom":
                String metadata=null;
                for (AccessibilityNodeInfo source : handles.values()) {
                    if (!source.isVisibleToUser() || source.isPassword()) continue;
                    String exported=source.getExtras().getString("Agent_Mobile.dom.v1");
                    // Preserve the public metadata key used by pre-rename apps.
                    if (exported==null) exported=source.getExtras().getString("agent_android.dom.v1");
                    if (exported==null) continue;
                    check(metadata==null && exported.length()<=16384,"ambiguous_dom");
                    metadata=exported;
                }
                guard();
                return result.put("document",metadata==null ? "" : metadata);
            case "read":
                String body=str(node.getText());
                int count=body.codePointCount(0,body.length());
                int begin=Math.min(q.getInt("offset"),count);
                int end=Math.min(begin+q.getInt("limit"),count);
                return result.put("offset",begin).put("total",count)
                    .put("text",body.substring(body.offsetByCodePoints(0,begin),body.offsetByCodePoints(0,end)));
            case "long_press":
                check(node.isLongClickable() && node.performAction(
                    AccessibilityNodeInfo.ACTION_LONG_CLICK),"long_press_rejected");
                break;
            case "tap":
                if (node.isClickable() && !q.optBoolean("touch",false)) {
                    check(node.performAction(AccessibilityNodeInfo.ACTION_CLICK),"tap_rejected");
                } else {
                    Rect b=new Rect(); node.getBoundsInScreen(b);
                    check(b.intersect(0,0,width,height),"off_screen");
                    check(getUiDevice().click(b.centerX(),b.centerY()),"tap_rejected");
                }
                break;
            case "clear":
            case "fill":
                check(node.isEditable() && !node.isPassword() && node.isFocused(),"need_focused_editor");
                boolean clear="clear".equals(op);
                String old=str(node.getText());
                check(clear || old.trim().isEmpty() || "\u200b".equals(old) || q.optBoolean("replace"),"occupied");
                String value=clear ? "" : q.getString("value");
                check(clear || value.length()>0 && value.length()<=8192,"text_length");
                Bundle args=new Bundle();
                boolean notify=!clear && q.optBoolean("notify");
                String staged=notify ? value+" " : value;
                args.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE,staged);
                check(node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT,args),"fill_rejected");
                SystemClock.sleep(120);
                guard();
                if (notify && node.refresh() && node.isFocused() && !node.isPassword()
                        && staged.equals(str(node.getText()))
                        && node.getTextSelectionStart()==staged.length()
                        && node.getTextSelectionEnd()==staged.length()) {
                    guard();
                    getUiDevice().pressDelete();
                    SystemClock.sleep(120);
                    guard();
                }
                result.put("verified",node.refresh() && !node.isPassword() && value.equals(str(node.getText())));
                break;
            case "point":
                int x=q.getInt("x"),y=q.getInt("y");
                point(x,y); check(getUiDevice().click(x,y),"tap_rejected"); break;
            case "swipe":
                int a=q.getInt("x"),b=q.getInt("y"),c=q.getInt("x2"),d=q.getInt("y2");
                point(a,b); point(c,d);
                int samples=q.optInt("gestureSteps",55);
                check(samples>=16 && samples<=100,"invalid_gesture");
                check(getUiDevice().swipe(a,b,c,d,samples),"swipe_rejected");
                if (trace) result.put("gesture_steps",samples);
                break;
            case "native_scroll":
                check(node!=null && node.isScrollable() && q.has("forward"),"scroll_target_changed");
                int action=q.getBoolean("forward") ? AccessibilityNodeInfo.ACTION_SCROLL_FORWARD
                        : AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD;
                check(node.performAction(action),"scroll_rejected");
                break;
            case "back": check(getUiDevice().pressBack(),"back_rejected"); break;
            default: throw new IllegalStateException("unknown_action");
        }
        long sentAt=trace ? System.nanoTime() : 0L;
        result.put("sent",true);
        if (afterMs>=0 && result.optBoolean("verified",true)) {
            // Do the same guarded observation here, after the requested delay.
            // A failed observation must not erase a successful dispatch.
            if (afterMs>0) SystemClock.sleep(afterMs);
            try {
                result.put("after",snapshot(true,false));
            } catch (Exception failure) {
                result.put("after",new JSONObject().put("error","observation_lost"));
            }
        }
        if (trace) {
            result.put("precheck_us",(dispatch-start)/1000L)
                .put("input_us",(sentAt-dispatch)/1000L)
                .put("after_us",(System.nanoTime()-sentAt)/1000L);
        }
        return result;
    }
    // Keep the deflater's backing buffer until send completes. Never duplicate
    // a multi-megabyte frame just to hand it to the transport.
    private static final class FrameBuffer extends ByteArrayOutputStream {
        private static final byte[] END = {'A','M','3','.',10};
        FrameBuffer() { super(32768); }

        void send(OutputStream wire, boolean escape) throws IOException {
            if (!escape) {
                if (buf.length-count>=END.length) {
                    System.arraycopy(END,0,buf,count,END.length);
                    wire.write(buf,0,count+END.length);
                } else {
                    writeTo(wire);
                    wire.write(END);
                }
                return;
            }
            // Quote LF and ESC only. Reserve trailer room in the last chunk.
            byte[] chunk=new byte[Math.min(65536,2*count+END.length)];
            int n=0;
            for (int i=0;i<count;i++) {
                byte value=buf[i];
                if (n+2>chunk.length-END.length) {
                    wire.write(chunk,0,n);
                    n=0;
                }
                if (value==10 || value==27) {
                    chunk[n++]=27;
                    chunk[n++]=(byte)(value==10 ? 1 : 2);
                } else chunk[n++]=value;
            }
            System.arraycopy(END,0,chunk,n,END.length);
            wire.write(chunk,0,n+END.length);
        }
    }

    public void testSession() throws Exception {
        allowed=getParams().getString("target");
        check(allowed!=null && allowed.length()>0,"missing_package");
        initReader();
        Configurator.getInstance().setWaitForIdleTimeout(100).setWaitForSelectorTimeout(350)
                .setActionAcknowledgmentTimeout(200).setScrollAcknowledgmentTimeout(250);
        BufferedReader input = new BufferedReader(new InputStreamReader(
                new FileInputStream(FileDescriptor.in), StandardCharsets.UTF_8));
        FileOutputStream wire=new FileOutputStream(FileDescriptor.out);
        PrintWriter reply = new PrintWriter(new OutputStreamWriter(
                wire, StandardCharsets.UTF_8), true);
        // Write literal LF (never the JVM line separator) to probe the same
        // output path as the pixels. The leading LF ends runner progress text.
        wire.write("\nAM1 {\"ready\":true,\"inline\":true,\"region\":3}\n"
            .getBytes(StandardCharsets.US_ASCII));
        wire.flush();
        String line;
        while ((line=input.readLine())!=null && line.length()<128000) {
            JSONObject response;
            FrameBuffer pixels=null;
            boolean escape=false;
            try {
                JSONObject q=new JSONObject(line);
                if ("close".equals(q.optString("op"))) return;
                if ("capture".equals(q.optString("op"))) {
                    escape=q.optBoolean("escapeLF",false);
                    long start=System.nanoTime();
                    pixels=capture(q);
                    response=new JSONObject().put("frameBytes",pixels==null?0:pixels.size())
                        .put("escaped",escape)
                        .put("encode_us",(System.nanoTime()-start)/1000L);
                } else response=handle(q);
            } catch (IllegalStateException e) {
                String reason=String.valueOf(e.getMessage());
                response=new JSONObject().put("error",reason.matches("[a-z_]{2,48}")?reason:"ui_failed");
            } catch (Exception e) {
                response=new JSONObject().put("error","ui_failed");
            }
            reply.println("AM1 "+response.toString());
            if (pixels!=null && response.has("frameBytes")) {
                pixels.send(wire,escape);
                wire.flush();
            }
        }
    }
}
