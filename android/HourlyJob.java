package app.tensionpulse.mobile;

import android.app.job.*;
import android.content.*;
import java.util.Scanner;
import java.util.concurrent.atomic.AtomicBoolean;
import org.json.JSONObject;

public final class HourlyJob extends JobService {
    static final AtomicBoolean busy=new AtomicBoolean();
    private Thread worker;

    static String[] run(Context context,boolean demo)throws Exception{
        if(!busy.compareAndSet(false,true))return null;
        try(Scanner file=new Scanner(context.getAssets().open("config.json"),"UTF-8")){
            String[] result=PhoneRun.calculate(new JSONObject(file.useDelimiter("\\A").next()),demo);
            if(!demo && !Thread.currentThread().isInterrupted()){
                context.getSharedPreferences("pulse",0).edit().putString("score",result[0])
                    .putString("status",result[1]).putString("details",result[2]).apply();
            }
            return result;
        }finally{busy.set(false);}
    }

    @Override public boolean onStartJob(JobParameters args){
        worker=new Thread(()->{
            try{run(this,false);}
            catch(InterruptedException stopped){return;}
            catch(Exception ignored){}
            finishOnMainThread(args,Thread.currentThread());
        });
        worker.start();
        return true;
    }
    private void finishOnMainThread(JobParameters args,Thread thread){
        new android.os.Handler(getMainLooper()).post(()->{
            if(worker==thread){worker=null;jobFinished(args,false);}
        });
    }
    @Override public boolean onStopJob(JobParameters args){
        if(worker!=null)worker.interrupt();
        worker=null;
        return false;
    }
}
