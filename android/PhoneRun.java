package app.tensionpulse.mobile;

import java.time.*;
import java.time.format.DateTimeFormatter;
import java.util.*;
import java.util.concurrent.*;
import org.json.*;

final class PhoneRun {
    static String label(String name){
        switch(name){
            case "oil_brent":return "نفت برنت";
            case "gold":return "طلا";
            case "tel_aviv_125":return "شاخص تل‌آویو ۱۲۵";
            case "wiki_nuclear_program":return "ویکی‌پدیا · برنامه هسته‌ای";
            case "wiki_hormuz":return "ویکی‌پدیا · تنگه هرمز";
            case "wiki_irgc":return "ویکی‌پدیا · سپاه";
            case "wiki_proxy_conflict":return "ویکی‌پدیا · درگیری نیابتی";
            case "gdelt_iran_israel_vol":return "خبر · ایران و اسرائیل";
            case "gdelt_iran_us_vol":return "خبر · ایران و آمریکا";
            case "gdelt_nuclear_vol":return "خبر · هسته‌ای";
            case "gdelt_escalation_terms":return "خبر · تشدید تنش";
            case "gdelt_iran_israel_tone":return "لحن خبر · ایران و اسرائیل";
            case "iran_internet_bgp":return "اینترنت · BGP";
            case "iran_internet_ping":return "اینترنت · پینگ";
            default:return name;
        }
    }
    static String fmt(double v){return String.format(new Locale("fa"),"%.1f",v);}
    static String timestamp(){
        return ZonedDateTime.now(ZoneId.of("Asia/Tehran")).format(DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm",Locale.ROOT));
    }
    static double[] normalize(JSONObject s,JSONObject cfg,double[] raw)throws Exception{
        boolean compact=s.getString("source").equals("ioda");
        double[] x=raw;
        if(compact)x=Arrays.stream(raw).filter(Double::isFinite).toArray();
        double[] z=LocalScore.normalize(x,s,cfg),aligned=new double[PublicFeeds.DAYS];
        Arrays.fill(aligned,Double.NaN);
        int k=0;
        for(int i=0;i<raw.length;i++)
            if(!compact||Double.isFinite(raw[i]))aligned[i]=z[k++];
        return aligned;
    }
    static String[] calculate(JSONObject cfg,boolean demo)throws Exception{
        long today=LocalDate.now(ZoneOffset.UTC).toEpochDay();
        JSONArray streams=cfg.getJSONArray("streams");
        Map<String,double[]> z=new HashMap<>();
        Map<JSONObject,Future<double[]>> tasks=new LinkedHashMap<>();
        ExecutorService web=Executors.newFixedThreadPool(4),news=Executors.newSingleThreadExecutor();
        StringBuilder health=new StringBuilder();
        int files=0;
        long deadline=System.nanoTime()+TimeUnit.SECONDS.toNanos(240);
        try{
            for(int i=0;i<streams.length();i++){
                JSONObject s=streams.getJSONObject(i);
                if(!s.optBoolean("enabled",true))continue;
                String kind=s.getString("source");
                if(kind.equals("csv")){files++;continue;}
                tasks.put(s,(kind.equals("gdelt")?news:web).submit(()->{
                    if(!demo)return PublicFeeds.load(s,today);
                    double[] sample=new double[PublicFeeds.DAYS];
                    for(int j=0;j<sample.length;j++)sample[j]=100+j%9;
                    sample[sample.length-1]+=15*s.getDouble("direction");
                    return sample;
                }));
            }
            for(Map.Entry<JSONObject,Future<double[]>> entry:tasks.entrySet()){
                JSONObject s=entry.getKey();
                String name=s.getString("name");
                health.append("\n").append(label(name)).append("   ");
                try{
                    double[] raw=entry.getValue().get(Math.max(0,deadline-System.nanoTime()),TimeUnit.NANOSECONDS);
                    double[] series=normalize(s,cfg,raw);
                    z.put(name,series);
                    int lag=PublicFeeds.DAYS-raw.length;
                    health.append(!Double.isFinite(series[raw.length-1])?"سابقه ناکافی":
                        lag>cfg.getJSONObject("health").getInt("stale_days")?"کهنه":lag==0?"روز ناقص":"تا "+LocalDate.ofEpochDay(today-lag));
                }catch(ExecutionException e){
                    health.append("HTTP 429".equals(e.getCause().getMessage())?"محدودیت درخواست":"خطای دریافت");
                }catch(TimeoutException e){health.append("پایان مهلت");}
            }
        }finally{web.shutdownNow();news.shutdownNow();}
        double min=cfg.getJSONObject("health").getDouble("min_coverage");
        String score="نامشخص", details="پوشش ۰٪",state="داده‌ی کافی دریافت نشد",ref="روز معتبر در دسترس نیست";
        boolean first=true;
        for(int i=PublicFeeds.DAYS-1;i>=0;i--){
            double[] r=LocalScore.day(cfg,z,i);
            if(!Double.isFinite(r[0]))continue;
            int lag=PublicFeeds.DAYS-1-i;
            String date=LocalDate.ofEpochDay(today-lag).toString();
            if(first){
                first=false;
                details="تاریخ داده "+date+(lag==0?" · روز ناقص":"")+"\nپوشش "+fmt(100*r[1])+"٪";
                if(lag>cfg.getJSONObject("health").getInt("stale_days"))state="داده‌ی کهنه";
                else if(r[1]<min)state="پوشش ناکافی";
                else{
                    score=fmt(r[0])+" از ۱۰۰";
                    state=r[1]<cfg.getJSONObject("coverage").getDouble("low_threshold")?"اطمینان پایین":"پوشش کافی";
                }
            }
            if(r[1]>=min){
                ref=score.equals("نامشخص")?"آخرین امتیاز با پوشش کافی "+fmt(r[0])+" در "+date:"";
                break;
            }
        }
        return new String[]{score,(demo?"داده‌ی ساختگی · ":"")+state,
            details+"\nمحاسبه به وقت تهران "+timestamp()+"\n"+ref+"\n"+z.size()+" از "+tasks.size()+
            " دریافت شد · "+files+" فایل محلی موجود نیست"+health};
    }
}
