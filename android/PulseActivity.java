package app.tensionpulse.mobile;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Bundle;
import android.text.InputType;
import android.view.View;
import android.widget.*;
import java.io.InputStream;
import java.net.URL;
import java.text.NumberFormat;
import java.util.Locale;
import java.util.Scanner;
import javax.net.ssl.HttpsURLConnection;
import org.json.JSONObject;

public class PulseActivity extends Activity {
    private static final String PORTAL="__PORTAL__";
    private final NumberFormat numbers=NumberFormat.getNumberInstance(new Locale("fa"));
    private LinearLayout body;
    private TextView score, status, info;
    private EditText server, token;
    private Button submit;
    private volatile Thread task;

    private int dp(int n){return Math.round(n*getResources().getDisplayMetrics().density);}
    private void style(View v,String color){
        GradientDrawable bg=new GradientDrawable();
        bg.setColor(Color.parseColor(color));
        bg.setCornerRadius(dp(18));
        v.setBackground(bg);
        v.setPadding(dp(16),dp(13),dp(16),dp(13));
        LinearLayout.LayoutParams lp=new LinearLayout.LayoutParams(-1,-2);
        lp.bottomMargin=dp(10);
        body.addView(v,lp);
    }
    private TextView text(String value,int size,String fg,String bg){
        TextView t=new TextView(this);
        t.setText(value);t.setTextSize(size);t.setTextColor(Color.parseColor(fg));
        t.setTextDirection(View.TEXT_DIRECTION_RTL);
        if(size>=20)t.setTypeface(Typeface.DEFAULT_BOLD);
        t.setLineSpacing(dp(4),1);
        style(t,bg);
        return t;
    }
    private Button button(String label, View.OnClickListener action){
        Button b=new Button(this);
        b.setText(label);b.setTextSize(16);b.setTextColor(Color.WHITE);
        b.setOnClickListener(action);style(b,"#007466");return b;
    }
    private EditText field(String hint,int type){
        EditText e=new EditText(this);
        e.setSingleLine(true);e.setHint(hint);e.setInputType(type);e.setSaveEnabled(false);
        e.setTextDirection(View.TEXT_DIRECTION_LTR);style(e,"#ffffff");return e;
    }
    private void browser(String path){
        try{
            Intent intent=new Intent(Intent.ACTION_VIEW,Uri.parse(path.startsWith("https://") ? path : PORTAL+path));
            Bundle tab=new Bundle();
            tab.putBinder("android.support.customtabs.extra.SESSION",null);
            tab.putInt("android.support.customtabs.extra.TOOLBAR_COLOR",Color.parseColor("#073e3d"));
            intent.putExtras(tab);
            startActivity(intent);
        }
        catch(android.content.ActivityNotFoundException ex){status.setText("مرورگر در دسترس نیست.");}
    }
    @Override public void onCreate(Bundle state){
        super.onCreate(state);
        numbers.setMaximumFractionDigits(1);
        ScrollView scroll=new ScrollView(this);
        scroll.setFitsSystemWindows(true);
        scroll.setBackgroundColor(Color.parseColor("#eef5f2"));
        body=new LinearLayout(this);
        body.setOrientation(LinearLayout.VERTICAL);
        body.setLayoutDirection(View.LAYOUT_DIRECTION_RTL);
        body.setPadding(dp(18),dp(32),dp(18),dp(32));
        scroll.addView(body);setContentView(scroll);
        text("نبض تنش",27,"#093d3d","#eef5f2");
        score=text("—   از ۱۰۰",35,"#98f3d4","#073e3d");
        status=text("محاسبه با درخواست شما",17,"#12383a","#ffffff");
        status.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        info=text("برای محاسبه‌ی آنلاین، صفحه‌ی خصوصی در مرورگر باز می‌شود. در آن صفحه «محاسبه‌ی الآن» را بزنید.",15,"#375c5c","#eef5f2");
        button("نتایج ساعتی و اجرای دستی در GitHub",v->browser(
            "https://github.com/amirparsamobile87-design/tension-pulse/actions/workflows/hourly.yml"));
        if(!PORTAL.isEmpty()){
            button("محاسبه‌ی آنلاین در مرورگر",v->browser("instant"));
            button("داشبورد آزمایشی",v->browser("v15/"));
        }else info.setText("برای محاسبه‌ی آنلاین به سرور شخصی وصل شوید.");
        button("آزمون آفلاین با داده‌ی ساختگی",v->{
            if(task!=null)return;
            double[] z={0.6,1.3,0.2,1.8};
            double sum=0;
            for(double value:z)sum+=Math.max(0,value);
            score.setText(numbers.format(100/(1+Math.exp(2-sum/z.length)))+" از ۱۰۰");
            status.setText("داده‌ی ساختگی · آزمون آفلاین");
            info.setText("چهار ورودی ثابت آزمایشگاه با وزن برابر. این عدد مربوط به وضعیت فعلی نیست.");
        });
        text("محاسبه مستقیم با سرور شخصی",19,"#093d3d","#eef5f2");
        server=field("https://example.com",InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_VARIATION_URI);
        token=field("کلید دسترسی سرور",InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_VARIATION_PASSWORD);
        submit=button("محاسبه‌ی الآن در برنامه",v->start());
        text("آدرس و کلید فقط برای همین اتصال استفاده می‌شوند. دریافت دوباره لزوماً به معنی انتشار داده‌ی جدید نیست.",14,"#486566","#eef5f2");
    }
    private JSONObject request(String url,String key,String method)throws Exception{
        HttpsURLConnection c=(HttpsURLConnection)new URL(url).openConnection();
        c.setRequestMethod(method);c.setInstanceFollowRedirects(false);
        c.setConnectTimeout(15000);c.setReadTimeout(15000);c.setUseCaches(false);
        c.setRequestProperty("Authorization","Bearer "+key);
        try{
            int code=c.getResponseCode();
            if(code==401)throw new SecurityException();
            if(code!=200&&code!=202)throw new java.io.IOException();
            try(InputStream in=c.getInputStream(); Scanner s=new Scanner(in,"UTF-8")){
                return new JSONObject(s.useDelimiter("\\A").next());
            }
        }finally{c.disconnect();}
    }
    private void start(){
        String base=server.getText().toString().trim().replaceAll("/+$","");
        String key=token.getText().toString().trim();
        Uri uri=Uri.parse(base);
        if(!"https".equals(uri.getScheme())||uri.getHost()==null||uri.getUserInfo()!=null||
            uri.getQuery()!=null||uri.getFragment()!=null||key.isEmpty()){
            status.setText("آدرس HTTPS و کلید سرور را وارد کنید.");return;
        }
        submit.setEnabled(false);status.setText("در حال اتصال…");score.setText("—");info.setText("");
        task=new Thread(()->{
            try{
                String endpoint=base+"/api/score";
                JSONObject job=request(endpoint,key,"POST");
                for(int i=0;i<100&&job.getString("state").equals("running");i++){
                    String msg="منابع بررسی‌شده "+numbers.format(job.getInt("received"))+" از "+numbers.format(job.getInt("total"));
                    runOnUiThread(()->status.setText(msg));
                    Thread.sleep(1500);
                    job=request(endpoint+"/"+Uri.encode(job.getString("id")),key,"GET");
                }
                if(!"done".equals(job.getString("state")))throw new java.io.IOException();
                JSONObject r=job.getJSONObject("result");
                String value=r.isNull("score")?"نامشخص":numbers.format(r.getDouble("score"))+" از ۱۰۰";
                String label=("SYNTHETIC_TEST".equals(r.getString("mode"))?"داده‌ی ساختگی · ":"")+r.getString("status");
                String details="تاریخ داده "+r.getString("day")+(r.getBoolean("partial")?" · روز ناقص":"")+
                        "\nپوشش "+numbers.format(100*r.getDouble("coverage"))+"٪ · خطای دریافت "+numbers.format(r.getInt("failed"))+
                        "\nشروع "+job.getString("requested")+"\nپایان "+r.getString("finished");
                if(r.isNull("score")&&!r.isNull("raw_score"))
                    details="عدد خام با پوشش یا تازگی ناکافی "+numbers.format(r.getDouble("raw_score"))+" از ۱۰۰\n"+details;
                if(!r.isNull("reference")&&!r.getString("day").equals(r.getString("reference")))
                    details+="\nآخرین امتیاز با پوشش کافی "+numbers.format(r.getDouble("reference_score"))+" در "+r.getString("reference");
                org.json.JSONArray extra=r.optJSONArray("public_context");
                if(extra!=null && extra.length()>0){
                    details+="\n\nداده‌های عمومی مکمل · خارج از امتیاز و پوشش";
                    for(int i=0;i<extra.length();i++){
                        JSONObject row=extra.getJSONObject(i);
                        details+="\n\n"+row.getString("label")+" — ";
                        if(row.isNull("value")){details+="نامشخص";continue;}
                        details+=numbers.format(row.getLong("value"))+" · "+row.getString("day")
                                +" · "+numbers.format(row.getInt("lag"))+" روز قبل";
                        if("previous".equals(row.getString("state")))details+=" · آخرین مشاهده، دریافت ناموفق";
                        if("cached".equals(row.getString("state")))details+=" · ذخیره‌شده";
                    }
                }
                String result=details;
                runOnUiThread(()->{score.setText(value);status.setText(label);info.setText(result);});
            }catch(Exception e){
                runOnUiThread(()->status.setText(e instanceof SecurityException?"کلید پذیرفته نشد.":"نتیجه‌ی تازه در دسترس نیست. اتصال و داده‌های سرور را بررسی کنید."));
            }finally{runOnUiThread(()->{task=null;submit.setEnabled(true);});}
        });
        task.start();
    }
    @Override protected void onDestroy(){
        if(task!=null)task.interrupt();
        super.onDestroy();
    }
}
