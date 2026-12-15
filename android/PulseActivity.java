package app.tensionpulse.mobile;

import android.app.Activity;
import android.app.job.*;
import android.content.*;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Bundle;
import android.view.View;
import android.widget.*;

public class PulseActivity extends Activity {
    private LinearLayout body;
    private TextView score,status,info;
    private Button submit,demo;
    private static final int ID=20;
    private boolean running;
    private final SharedPreferences.OnSharedPreferenceChangeListener listener=(prefs,key)->{
        if(!running)restore();
    };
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
    @Override public void onCreate(Bundle state){
        super.onCreate(state);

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
        submit=button("محاسبه‌ی الآن روی گوشی",v->start(false));
        JobScheduler scheduler=getSystemService(JobScheduler.class);
        Switch hourly=new Switch(this);
        hourly.setText("به‌روزرسانی ساعتی روی گوشی");
        hourly.setTextSize(16);
        hourly.setChecked(scheduler.getPendingJob(ID)!=null);
        style(hourly,"#ffffff");
        hourly.setOnCheckedChangeListener((view,enabled)->{
            if(!enabled){scheduler.cancel(ID);return;}
            JobInfo job=new JobInfo.Builder(ID,new ComponentName(this,HourlyJob.class))
                .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).setPersisted(true)
                .setPeriodic(3600000L).build();
            if(scheduler.schedule(job)!=JobScheduler.RESULT_SUCCESS){
                view.setChecked(false);
                Toast.makeText(this,"زمان‌بندی انجام نشد",Toast.LENGTH_LONG).show();
            }
        });
        text("دریافت مستقیم از منابع عمومی اینترنت مصرف می‌کند. اندروید ممکن است اجرای ساعتی را برای حفظ باتری عقب بیندازد.",14,"#375c5c","#eef5f2");
        demo=button("آزمون آفلاین با داده‌ی ساختگی",v->start(true));
        info=text("برای شروع، محاسبه را بزنید یا به‌روزرسانی ساعتی را روشن کنید.",15,"#12383a","#ffffff");
    }
    private void restore(){
        SharedPreferences p=getSharedPreferences("pulse",0);
        if(p.contains("details")){
            score.setText(p.getString("score","—"));
            status.setText("آخرین اجرای ذخیره‌شده · "+p.getString("status",""));
            info.setText(p.getString("details",""));
        }
    }
    @Override protected void onStart(){
        super.onStart();
        getSharedPreferences("pulse",0).registerOnSharedPreferenceChangeListener(listener);
        if(!running)restore();
    }
    @Override protected void onStop(){
        getSharedPreferences("pulse",0).unregisterOnSharedPreferenceChangeListener(listener);
        super.onStop();
    }
    private void start(boolean synthetic){
        running=true;
        submit.setEnabled(false);demo.setEnabled(false);
        score.setText("—");
        status.setText(synthetic?"آزمون آفلاین":"در حال دریافت مستقیم…");
        info.setText(synthetic?"داده‌ی ساختگی":"بررسی منابع تا چهار دقیقه طول می‌کشد.");
        Context app=getApplicationContext();
        new Thread(()->{
            String[] answer;
            try{answer=HourlyJob.run(app,synthetic);}
            catch(Exception error){answer=new String[]{"—","خطای محاسبه","نتیجه‌ی تازه در دسترس نیست."};}
            String[] result=answer;
            runOnUiThread(()->{
                if(isDestroyed())return;
                running=false;
                submit.setEnabled(true);demo.setEnabled(true);
                if(result==null){
                    status.setText("محاسبه‌ای در حال اجراست");
                    return;
                }
                score.setText(result[0]);status.setText(result[1]);info.setText(result[2]);
            });
        }).start();
    }
}
