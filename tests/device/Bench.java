package local.agent_mobile.bench;

import android.app.Activity;
import android.os.Bundle;
import android.view.View;
import android.widget.*;
import android.text.*;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.Color;
import android.view.accessibility.AccessibilityNodeInfo;
import android.content.pm.ApplicationInfo;

public final class Bench extends Activity {
    private String saved;
    private LinearLayout column;
    private void reset() {
        column = new LinearLayout(this);
        column.setOrientation(LinearLayout.VERTICAL);
        column.setPadding(18, 16, 18, 12);
        setContentView(column);
    }
    private TextView label(String text) {
        TextView v = new TextView(this);
        v.setTextSize(21);
        v.setText(text);
        column.addView(v);
        return v;
    }
    private void button(String text, View.OnClickListener action) {
        Button b = new Button(this);
        b.setText(text);
        b.setTextSize(18);
        b.setOnClickListener(action);
        column.addView(b);
    }
    public void onCreate(Bundle state) {
        super.onCreate(state);
        home();
    }
    private void home() {
        reset();
        label("测试笔记");
        button("新建笔记", v -> editor(""));
        if (saved!=null) button("打开草稿", v -> editor(saved));
        button("测试列表", v -> list());
        button("延时加载", v -> {
            reset();
            TextView tv = label("加载中");
            tv.postDelayed(() -> tv.setText("加载完成"), 650);
            button("返回主页", ignored -> home());
        });
        button("计数按钮", new View.OnClickListener() {
            int n;
            public void onClick(View v) { ((TextView)v).setContentDescription("计数"+(++n)); }
        });
        column.getChildAt(column.getChildCount()-1).setOnLongClickListener(v -> {
            v.setContentDescription("长按成功");
            return true;
        });
        button("网页测试", v -> web());
        button("绘制测试", v -> drawn());
        button("文章测试", v -> article());
        button("同名测试", v -> courses(false));
    }
    private void courses(boolean reversed) {
        reset();
        label("课程列表");
        button("交换次序",v -> courses(!reversed));
        for (int i=0;i<2;i++) {
            final String title=(i==0 ^ reversed)?"工程概论":"高等数学";
            LinearLayout row=new LinearLayout(this);
            column.addView(row);
            TextView caption=new TextView(this);
            caption.setText(title);
            row.addView(caption);
            Button view=new Button(this);
            view.setText("查看");
            view.setOnClickListener(v->{
                reset();
                label(title+"详情");
                button("返回主页",ignored -> home());
            });
            row.addView(view);
        }
        button("返回主页",v->home());
    }
    private void article() {
        reset();
        button("返回主页", v -> home());
        StringBuilder b=new StringBuilder();
        for(int i=0;i<1200;i++)b.append("文章测量🙂\n");
        label(b.toString()).setContentDescription("长文");
    }
    private void drawn() {
        reset();
        label("自绘页面");
        button("返回主页", v -> home());
        View canvas = new View(this) {
            protected void onDraw(Canvas c) {
                c.drawColor(Color.WHITE);
                Paint p=new Paint(Paint.ANTI_ALIAS_FLAG);
                p.setTextSize(47); p.setColor(Color.BLACK);
                c.drawText("CANVAS 2468", 24, 120, p);
            }
        };
        column.addView(canvas,new LinearLayout.LayoutParams(-1,260));
    }
    // A local HTML fixture. A cooperating debug app exports only explicitly marked text.
    private void web() {
        reset();
        label("网页测试页");
        button("返回主页", v -> home());
        TextView state=label("本地加载");
        WebView web=new WebView(this);
        column.addView(web,new LinearLayout.LayoutParams(-1,520));
        web.getSettings().setAllowFileAccess(false);
        web.getSettings().setAllowContentAccess(false);
        web.getSettings().setJavaScriptEnabled(true);
        web.setWebViewClient(new WebViewClient(){
            @Override public void onPageFinished(WebView view,String url) {
                if ((getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE)==0) return;
                view.evaluateJavascript("Array.from(document.querySelectorAll('[data-agent]'),function(e){return {tag:e.tagName,text:e.innerText.slice(0,160)}})",data -> {
                    state.setAccessibilityDelegate(new View.AccessibilityDelegate(){
                        public void onInitializeAccessibilityNodeInfo(View v,AccessibilityNodeInfo info){
                            super.onInitializeAccessibilityNodeInfo(v,info);
                            info.getExtras().putString("Agent_Mobile.dom.v1",data);
                        }
                    });
                    state.setText("网页就绪");
                });
            }
        });
        web.loadDataWithBaseURL(null,"<html lang='en'><body><h1 data-agent>Lesson One</h1>"
            +"<button style='font-size:28px' data-agent onclick=\"this.innerText='Opened'\">Open lesson</button>"
            +"<p>Not exported</p></body></html>","text/html","UTF-8",null);
    }
    private void editor(String value) {
        reset();
        label("编辑笔记");
        EditText body = new EditText(this);
        body.setContentDescription("正文");
        body.setId(android.R.id.edit);
        body.setMinLines(2);
        body.setMaxLines(4);
        body.setShowSoftInputOnFocus(false);
        column.addView(body);
        TextView count = label("");
        body.addTextChangedListener(new TextWatcher() {
            public void beforeTextChanged(CharSequence s,int start,int old,int n) {}
            public void afterTextChanged(Editable s) {}
            public void onTextChanged(CharSequence s,int start,int before,int n) {
                count.setText("已输入"+Character.codePointCount(s,0,s.length())+"字");
            }
        });
        body.setText(value);
        button("保存草稿", v -> { saved = body.getText().toString(); home(); });
        button("返回主页", v -> home());
        body.requestFocus();
    }
    private void list() {
        reset();
        label("测试滚动");
        button("返回主页", v -> home());
        ScrollView list = new ScrollView(this);
        column.addView(list);
        column = new LinearLayout(this);
        column.setOrientation(LinearLayout.VERTICAL);
        list.addView(column);
        for (int i=1;i<=19;i++) button("选项 " + i, v -> home());
    }
}
