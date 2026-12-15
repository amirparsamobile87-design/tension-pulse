package app.tensionpulse.mobile;

import org.json.*;
import java.util.*;

final class LocalScore {
    static double median(double[] a, int n) {
        Arrays.sort(a,0,n);
        return (a[(n-1)/2]+a[n/2])/2;
    }

    // Daily arrays run oldest to newest. Missing observations stay NaN.
    static double[] normalize(double[] raw, JSONObject s, JSONObject cfg) throws JSONException {
        int window=cfg.getInt("baseline_days"), minimum=cfg.getInt("min_baseline_days");
        int smooth=s.optInt("smooth",1);
        boolean change="pct_change_5d".equals(s.optString("transform"));
        double[] x=new double[raw.length], z=new double[raw.length], base=new double[window];
        Arrays.fill(z,Double.NaN);
        for(int i=0;i<x.length;i++){
            int count=0;
            double sum=0;
            for(int j=Math.max(0,i-smooth+1);j<=i;j++){
                double v=raw[j];
                if(change)v=j<5||raw[j-5]==0?Double.NaN:v/raw[j-5]-1;
                if(Double.isFinite(v)){sum+=v;count++;}
            }
            x[i]=count==0?Double.NaN:sum/count;
            if(count==0)continue;
            int n=0;
            for(int j=Math.max(0,i-window);j<i;j++)
                if(Double.isFinite(x[j]))base[n++]=x[j];
            if(n<minimum)continue;
            double m=median(base,n), total=0;
            for(int j=0;j<n;j++){
                base[j]=Math.abs(base[j]-m);
                total+=base[j];
            }
            double scale=1.4826*median(base,n);
            if(scale==0)scale=1.2533*total/n;
            scale=Math.max(scale,Math.max(0.05*Math.abs(m),Math.max(1e-6,s.optDouble("min_scale",0))));
            z[i]=Math.max(-6,Math.min(10,(x[i]-m)/scale))*s.getDouble("direction");
        }
        return z;
    }

    static double[] day(JSONObject cfg, Map<String,double[]> z,int index)throws JSONException{
        JSONArray streams=cfg.getJSONArray("streams");
        double denominator=0,available=0,sum=0;
        for(int i=0;i<streams.length();i++){
            JSONObject s=streams.getJSONObject(i);
            if(!s.optBoolean("enabled",true))continue;
            double w=s.getDouble("weight");
            denominator+=w;
            String name=s.getString("name");
            double[] data=z.get(name);
            if(data==null||!Double.isFinite(data[index]))continue;
            available+=w;
            double v=data[index];
            if(name.endsWith("_tone")){
                double[] volume=z.get(name.substring(0,name.length()-5)+"_vol");
                double a=volume==null?Double.NaN:volume[index];
                v*=Double.isNaN(a)?.35:.2+.8*Math.min(1,Math.max(0,a));
            }
            sum+=w*Math.max(0,v);
        }
        JSONObject score=cfg.getJSONObject("score");
        double value=available==0?Double.NaN:100/(1+Math.exp(-score.getDouble("steepness")*
                (sum/denominator-score.getDouble("center"))));
        return new double[]{value,available/denominator};
    }
}
