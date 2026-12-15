package app.tensionpulse.mobile;

import java.io.*;
import java.net.*;
import java.time.*;
import java.util.*;
import org.json.*;

final class PublicFeeds {
    static final int DAYS=90;
    private static long nextNews;
    private static synchronized void pace() throws InterruptedException {
        long wait=nextNews-System.currentTimeMillis();
        if(wait>0)Thread.sleep(wait);
        nextNews=System.currentTimeMillis()+15000;
    }
    private static JSONObject get(String address)throws Exception{
        HttpURLConnection c=(HttpURLConnection)new URL(address).openConnection();
        c.setConnectTimeout(12000);
        c.setReadTimeout(25000);
        c.setInstanceFollowRedirects(false);
        c.setUseCaches(false);
        c.setRequestProperty("User-Agent","TensionPulse/20 (Android; public data research)");
        try{
            int code=c.getResponseCode();
            if(code!=200){
                if(code==429 && address.contains("api.gdeltproject.org")){
                    long seconds=c.getHeaderFieldInt("Retry-After",30);
                    synchronized(PublicFeeds.class){
                        nextNews=Math.max(nextNews,c.getHeaderFieldDate("Retry-After",
                                System.currentTimeMillis()+seconds*1000));
                    }
                }
                throw new IOException("HTTP "+code);
            }
            try(InputStream in=c.getInputStream()){
                ByteArrayOutputStream data=new ByteArrayOutputStream();
                byte[] buf=new byte[8192];
                for(int n;(n=in.read(buf))!=-1;){
                    if(Thread.interrupted())throw new InterruptedException();
                    if(data.size()+n>4000000)throw new IOException();
                    data.write(buf,0,n);
                }
                return new JSONObject(data.toString("UTF-8"));
            }
        }finally{c.disconnect();}
    }
    static String encode(String v)throws Exception{return URLEncoder.encode(v,"UTF-8");}
    static String date(long day){return LocalDate.ofEpochDay(day).toString().replace("-","");}
    static long parse(String date){return LocalDate.parse(date.substring(0,8),
            java.time.format.DateTimeFormatter.BASIC_ISO_DATE).toEpochDay();}

    static double[] load(JSONObject s,long today)throws Exception{
        String kind=s.getString("source");
        long start=today-DAYS+1;
        double[] raw=new double[DAYS];
        Arrays.fill(raw,Double.NaN);
        TreeMap<Long,Double> values=new TreeMap<>();
        boolean market=kind.equals("yahoo");
        if(market){
            JSONObject chart=get("https://query1.finance.yahoo.com/v8/finance/chart/"+encode(s.getString("symbol"))+
                "?interval=1d&period1="+start*86400+"&period2="+(today+1)*86400)
                .getJSONObject("chart").getJSONArray("result").getJSONObject(0);
            JSONArray ts=chart.getJSONArray("timestamp");
            JSONArray close=chart.getJSONObject("indicators").getJSONArray("quote").getJSONObject(0).getJSONArray("close");
            for(int i=0;i<ts.length();i++)
                if(!close.isNull(i))values.put(ts.getLong(i),close.getDouble(i));
        }else if(kind.equals("wikipedia")){
            JSONArray items=get("https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user/"+
                encode(s.getString("article"))+"/daily/"+date(start)+"/"+date(today)).getJSONArray("items");
            for(int i=0;i<items.length();i++){
                JSONObject row=items.getJSONObject(i);
                values.put(parse(row.getString("timestamp"))*86400,row.getDouble("views"));
            }
        }else if(kind.equals("gdelt")){
            pace();
            JSONArray rows=get("https://api.gdeltproject.org/api/v2/doc/doc?format=json&timespan=90d&mode="+
                s.getString("mode")+"&query="+encode(s.getString("query"))).getJSONArray("timeline")
                .getJSONObject(0).getJSONArray("data");
            for(int i=0;i<rows.length();i++){
                JSONObject row=rows.getJSONObject(i);
                String date=row.getString("date");
                values.put(parse(date)*86400+LocalTime.parse(date.substring(9,15),
                    java.time.format.DateTimeFormatter.ofPattern("HHmmss",Locale.ROOT)).toSecondOfDay(),row.getDouble("value"));
            }
        }else if(kind.equals("ioda")){
            String source=s.getString("datasource");
            for(long d=start;d<=today;d+=30){
                if(d!=start)Thread.sleep(1000);
                JSONArray groups=get("https://api.ioda.inetintel.cc.gatech.edu/v2/signals/raw/country/"+
                    s.getString("country")+"?from="+d*86400+"&until="+(d+30)*86400+"&datasource="+source)
                    .getJSONArray("data");
                for(int i=0;i<groups.length();i++){
                    JSONArray group=groups.getJSONArray(i);
                    for(int j=0;j<group.length();j++){
                        JSONObject sig=group.getJSONObject(j);
                        if(!source.equals(sig.getString("datasource")))continue;
                        JSONArray samples=sig.getJSONArray("values");
                        long t=sig.getLong("from"),step=sig.getLong("step");
                        for(int k=0;k<samples.length();k++)
                            if(!samples.isNull(k))values.put(t+k*step,samples.getDouble(k));
                    }
                }
            }
        }
        int[] counts=new int[DAYS];
        int last=-1;
        for(Map.Entry<Long,Double> e:values.entrySet()){
            int i=(int)(e.getKey()/86400-start);
            if(i<0||i>=DAYS||!Double.isFinite(e.getValue()))continue;
            raw[i]=market||counts[i]==0?e.getValue():raw[i]+e.getValue();
            counts[i]++;
            last=i;
        }
        if(last<0)throw new IOException();
        for(int i=0;i<=last;i++){
            if(market && i>0 && counts[i]==0)raw[i]=raw[i-1];
            if(!market && counts[i]>0)raw[i]/=counts[i];
        }
        // No trailing days for rolling means. IODA drops missing daily bins.
        return Arrays.copyOf(raw,last+1);
    }
}
