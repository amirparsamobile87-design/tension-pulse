package app.tensionpulse.mobile;

import java.nio.file.*;
import java.util.*;
import org.json.*;

class Compare {
    public static void main(String[] args)throws Exception{
        JSONObject cfg=new JSONObject(Files.readString(Paths.get("config.json")));
        Map<String,double[]> z=new HashMap<>();
        JSONArray streams=cfg.getJSONArray("streams");
        for(int i=0;i<streams.length();i++){
            JSONObject s=streams.getJSONObject(i);
            if(!s.optBoolean("enabled",true)||s.getString("source").equals("csv"))continue;
            double[] sample=new double[90];
            for(int j=0;j<90;j++)sample[j]=100+(j*(i+1))%13;
            if(s.getString("name").endsWith("_vol"))sample[88]=Double.NaN;
            sample[89]+=16*s.getDouble("direction");
            z.put(s.getString("name"),PhoneRun.normalize(s,cfg,sample));
        }
        for(int j=0;j<90;j++){
            double[] r=LocalScore.day(cfg,z,j);
            System.out.println(r[0]+" "+r[1]);
        }
    }
}
