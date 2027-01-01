// Android 12+ test providers. Compiled with a stock JDK using reflection so
// the build needs no Android Studio installation. The system sets isMock.
import java.io.*;
import java.lang.reflect.*;

public final class LocationStream {
    private static final String[] SOURCES = {"gps", "network", "fused"};
    private static volatile long heartbeat = System.nanoTime();

    public static void main(String[] args) {
        int status = 0;
        try {
            run();
        } catch (Throwable error) {
            Throwable cause = error.getCause() == null ? error : error.getCause();
            System.out.println("error " + cause);
            status = 1;
        }
        System.exit(status);
    }

    static void run() throws Exception {
        Class.forName("android.os.Looper").getMethod("prepareMainLooper").invoke(null);
        Class<?> thread = Class.forName("android.app.ActivityThread");
        Object runtime = thread.getMethod("systemMain").invoke(null);
        Object base = thread.getMethod("getSystemContext").invoke(runtime);
        Class<?> context = Class.forName("android.content.Context");
        Object shell = context.getMethod("createPackageContext", String.class, int.class)
                .invoke(base, "com.android.shell", 0);
        Object lm = context.getMethod("getSystemService", String.class).invoke(shell, "location");
        Class<?> manager = Class.forName("android.location.LocationManager");
        Class<?> fix = Class.forName("android.location.Location");
        Class<?> bundle = Class.forName("android.os.Bundle");
        Method now = Class.forName("android.os.SystemClock").getMethod("elapsedRealtimeNanos");
        Method send = manager.getMethod("setTestProviderLocation", String.class, fix);
        Method remove = manager.getMethod("removeTestProvider", String.class);
        Thread cleanup = new Thread(() -> {
            for (String source : SOURCES) {
                try { remove.invoke(lm, source); }
                catch (Exception ignored) { /* host also attempts removal */ }
            }
        });
        Runtime.getRuntime().addShutdownHook(cleanup);
        // A stalled or disconnected desktop must not hold the last fix indefinitely.
        Thread timeout = new Thread(() -> {
            try {
                while (System.nanoTime() - heartbeat < 15000000000L) Thread.sleep(1000);
                System.exit(1);
            } catch (InterruptedException ignored) { }
        });
        timeout.setDaemon(true);
        timeout.start();
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, "UTF-8"));
        System.out.println("ready");
        System.out.flush();
        for (String line; (line = in.readLine()) != null;) {
            heartbeat = System.nanoTime();
            if (!line.isEmpty()) {
                String[] fields = line.split(" ");
                double lat = Double.parseDouble(fields[0]), lon = Double.parseDouble(fields[1]);
                if (!(Math.abs(lat) <= 90 && Math.abs(lon) <= 180)) throw new IllegalArgumentException();
                for (String name : SOURCES) {
                    Object f = fix.getConstructor(String.class).newInstance(name);
                    fix.getMethod("setLatitude", double.class).invoke(f, lat);
                    fix.getMethod("setLongitude", double.class).invoke(f, lon);
                    fix.getMethod("setTime", long.class).invoke(f, System.currentTimeMillis());
                    fix.getMethod("setElapsedRealtimeNanos", long.class).invoke(f, now.invoke(null));
                    fix.getMethod("setAccuracy", float.class).invoke(f, 3f);
                    fix.getMethod("setAltitude", double.class).invoke(f, 45.0);
                    fix.getMethod("setVerticalAccuracyMeters", float.class).invoke(f, 5f);
                    fix.getMethod("setSpeed", float.class).invoke(f, 0f);
                    fix.getMethod("setSpeedAccuracyMetersPerSecond", float.class).invoke(f, 0.5f);
                    fix.getMethod("setBearing", float.class).invoke(f, 0f);
                    fix.getMethod("setBearingAccuracyDegrees", float.class).invoke(f, 10f);
                    if (name.equals("gps")) {
                        Object extras = bundle.getConstructor().newInstance();
                        bundle.getMethod("putInt", String.class, int.class).invoke(extras, "satellites", 9);
                        fix.getMethod("setExtras", bundle).invoke(f, extras);
                    }
                    send.invoke(lm, name, f);
                }
            }
            System.out.println("ok");
            System.out.flush();
        }
    }
}
