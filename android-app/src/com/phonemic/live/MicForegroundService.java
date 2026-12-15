package com.phonemic.live;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ServiceInfo;
import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import android.media.audiofx.AcousticEchoCanceler;
import android.media.audiofx.AutomaticGainControl;
import android.media.audiofx.NoiseSuppressor;
import android.os.Build;
import android.os.IBinder;
import android.os.PowerManager;

import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;

public class MicForegroundService extends Service {
    public static final String ACTION_START = "com.phonemic.live.ACTION_START";
    public static final String ACTION_STOP = "com.phonemic.live.ACTION_STOP";
    public static final String ACTION_TOGGLE_MUTE = "com.phonemic.live.ACTION_TOGGLE_MUTE";
    public static final String ACTION_UPDATE_SETTINGS = "com.phonemic.live.ACTION_UPDATE_SETTINGS";

    public static final String EXTRA_MODE = "mode";
    public static final String EXTRA_GAIN = "gain";

    public static final String MODE_VOICE = "voice";
    public static final String MODE_STANDARD = "standard";
    public static final String MODE_RAW = "raw";

    public enum State {
        STOPPED,
        WAITING_PC,
        STREAMING,
        MUTED,
        ERROR
    }

    public interface StateListener {
        void onStateChanged(State state, float rmsLevel, String mode, float gain, String errorMsg);
    }

    private static final String CHANNEL_ID = "phonemic_live_channel";
    private static final int NOTIF_ID = 1001;
    private static final String PREFS_NAME = "phonemic_prefs";
    private static final String HOST = "127.0.0.1";
    private static final int PORT = 27190;
    private static final int SAMPLE_RATE = 48000;
    private static final int FRAME_SAMPLES = 480; // 10 ms at 48 kHz

    private static volatile StateListener listener;
    private static volatile State currentState = State.STOPPED;
    private static volatile float currentRms = 0f;
    private static volatile String currentMode = MODE_VOICE;
    private static volatile float currentGain = 1.0f;
    private static volatile String currentError = "";
    private static volatile boolean isMuted = false;

    private volatile boolean running = false;
    private volatile boolean restartRequested = false;
    private Thread workerThread;
    private PowerManager.WakeLock wakeLock;
    private volatile Socket activeSocket;

    public static void setListener(StateListener l) {
        listener = l;
        if (l != null) {
            l.onStateChanged(currentState, currentRms, currentMode, currentGain, currentError);
        }
    }

    public static State getState() {
        return currentState;
    }

    public static String getMode() {
        return currentMode;
    }

    public static float getGain() {
        return currentGain;
    }

    public static boolean isMuted() {
        return isMuted;
    }

    public static boolean isRunning() {
        return currentState != State.STOPPED;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        SharedPreferences prefs = getSharedPreferences(PREFS_NAME, MODE_PRIVATE);
        currentMode = prefs.getString(EXTRA_MODE, MODE_VOICE);
        currentGain = prefs.getFloat(EXTRA_GAIN, 1.0f);
        createNotificationChannel();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent != null ? intent.getAction() : ACTION_START;
        if (action == null) {
            action = ACTION_START;
        }

        if (ACTION_STOP.equals(action)) {
            stopStreaming();
            stopSelf();
            return START_NOT_STICKY;
        }

        if (ACTION_TOGGLE_MUTE.equals(action)) {
            if (running) {
                isMuted = !isMuted;
                if (activeSocket != null && !activeSocket.isClosed()) {
                    notifyState(isMuted ? State.MUTED : State.STREAMING, currentRms, "");
                } else {
                    notifyState(State.WAITING_PC, 0f, "");
                }
                updateNotification();
            }
            return START_STICKY;
        }

        if (ACTION_UPDATE_SETTINGS.equals(action)) {
            String newMode = intent.getStringExtra(EXTRA_MODE);
            float newGain = intent.getFloatExtra(EXTRA_GAIN, currentGain);
            boolean modeChanged = false;
            if (newMode != null && !newMode.equals(currentMode)) {
                currentMode = normalizeMode(newMode);
                modeChanged = true;
            }
            currentGain = clampGain(newGain);
            savePrefs();
            notifyState(currentState, currentRms, currentError);
            if (running && modeChanged) {
                restartRequested = true;
                closeActiveSocket();
            }
            return START_STICKY;
        }

        // ACTION_START
        if (intent != null) {
            if (intent.hasExtra(EXTRA_MODE)) {
                currentMode = normalizeMode(intent.getStringExtra(EXTRA_MODE));
            }
            if (intent.hasExtra(EXTRA_GAIN)) {
                currentGain = clampGain(intent.getFloatExtra(EXTRA_GAIN, currentGain));
            }
            savePrefs();
        }

        enterForeground();

        if (!running) {
            isMuted = false;
            startStreaming();
        } else {
            updateNotification();
        }

        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        stopStreaming();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private String normalizeMode(String mode) {
        if (MODE_STANDARD.equals(mode) || MODE_RAW.equals(mode) || MODE_VOICE.equals(mode)) {
            return mode;
        }
        return MODE_VOICE;
    }

    private float clampGain(float g) {
        if (g < 0.5f) return 0.5f;
        if (g > 3.0f) return 3.0f;
        return g;
    }

    private void savePrefs() {
        getSharedPreferences(PREFS_NAME, MODE_PRIVATE)
                .edit()
                .putString(EXTRA_MODE, currentMode)
                .putFloat(EXTRA_GAIN, currentGain)
                .apply();
    }

    private void enterForeground() {
        Notification notification = buildNotification();
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            startForeground(NOTIF_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE);
        } else {
            startForeground(NOTIF_ID, notification);
        }
    }

    private void updateNotification() {
        NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (nm != null && running) {
            nm.notify(NOTIF_ID, buildNotification());
        }
    }

    private void createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationChannel channel = new NotificationChannel(
                    CHANNEL_ID,
                    "PhoneMic Live",
                    NotificationManager.IMPORTANCE_LOW
            );
            channel.setDescription("Truyền micro trực tiếp tới máy tính qua ADB");
            NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
            if (nm != null) {
                nm.createNotificationChannel(channel);
            }
        }
    }

    private Notification buildNotification() {
        Intent openAppIntent = new Intent(this, MainActivity.class);
        openAppIntent.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        PendingIntent contentPi = PendingIntent.getActivity(
                this, 0, openAppIntent,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE
        );

        Intent muteIntent = new Intent(this, MicForegroundService.class);
        muteIntent.setAction(ACTION_TOGGLE_MUTE);
        PendingIntent mutePi = PendingIntent.getService(
                this, 1, muteIntent,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE
        );

        Intent stopIntent = new Intent(this, MicForegroundService.class);
        stopIntent.setAction(ACTION_STOP);
        PendingIntent stopPi = PendingIntent.getService(
                this, 2, stopIntent,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE
        );

        String title;
        String text;
        if (currentState == State.STREAMING) {
            title = "PhoneMic Live • Đang phát";
            text = "Micro đang truyền 48 kHz tới Laptop (" + modeLabel(currentMode) + ")";
        } else if (currentState == State.MUTED) {
            title = "PhoneMic Live • Đang tắt tiếng";
            text = "Nhấn Bật tiếng để nói tiếp";
        } else if (currentState == State.ERROR) {
            title = "PhoneMic Live • Lỗi";
            text = currentError;
        } else {
            title = "PhoneMic Live • Đang chờ PC";
            text = "Hãy mở PhoneMic PC trên laptop hoặc cắm cáp USB ADB";
        }

        Notification.Builder builder = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                ? new Notification.Builder(this, CHANNEL_ID)
                : new Notification.Builder(this);

        builder.setSmallIcon(R.drawable.ic_mic_notif)
                .setContentTitle(title)
                .setContentText(text)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .setContentIntent(contentPi)
                .addAction(new Notification.Action.Builder(
                        null,
                        isMuted ? "Bật tiếng" : "Tắt tiếng",
                        mutePi
                ).build())
                .addAction(new Notification.Action.Builder(
                        null,
                        "Dừng",
                        stopPi
                ).build());

        return builder.build();
    }

    private String modeLabel(String mode) {
        if (MODE_RAW.equals(mode)) return "Raw";
        if (MODE_STANDARD.equals(mode)) return "Tiêu chuẩn";
        return "Đàm thoại";
    }

    private void startStreaming() {
        running = true;
        acquireWakeLock();
        notifyState(State.WAITING_PC, 0f, "");
        updateNotification();

        workerThread = new Thread(this::streamLoop, "PhoneMicWorker");
        workerThread.start();
    }

    private void stopStreaming() {
        running = false;
        isMuted = false;
        closeActiveSocket();
        if (workerThread != null) {
            workerThread.interrupt();
            try {
                workerThread.join(1000);
            } catch (InterruptedException ignored) {
                Thread.currentThread().interrupt();
            }
            workerThread = null;
        }
        releaseWakeLock();
        notifyState(State.STOPPED, 0f, "");
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
            stopForeground(STOP_FOREGROUND_REMOVE);
        } else {
            stopForeground(true);
        }
    }

    private void closeActiveSocket() {
        Socket s = activeSocket;
        activeSocket = null;
        if (s != null) {
            try {
                s.close();
            } catch (IOException ignored) {
            }
        }
    }

    private void acquireWakeLock() {
        try {
            PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
            if (pm != null && wakeLock == null) {
                wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "PhoneMic:StreamLock");
                wakeLock.acquire();
            }
        } catch (Exception ignored) {
        }
    }

    private void releaseWakeLock() {
        try {
            if (wakeLock != null && wakeLock.isHeld()) {
                wakeLock.release();
            }
        } catch (Exception ignored) {
        } finally {
            wakeLock = null;
        }
    }

    private void notifyState(State state, float rms, String errorMsg) {
        currentState = state;
        currentRms = rms;
        currentError = errorMsg != null ? errorMsg : "";
        StateListener l = listener;
        if (l != null) {
            l.onStateChanged(state, rms, currentMode, currentGain, currentError);
        }
    }

    private AudioRecord createAudioRecord(String mode) {
        int minBuf = AudioRecord.getMinBufferSize(
                SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT
        );
        int bufSize = Math.max(minBuf, FRAME_SAMPLES * 2 * 4);

        int[] sources;
        if (MODE_RAW.equals(mode)) {
            sources = new int[]{MediaRecorder.AudioSource.UNPROCESSED, MediaRecorder.AudioSource.MIC};
        } else if (MODE_STANDARD.equals(mode)) {
            sources = new int[]{MediaRecorder.AudioSource.MIC};
        } else {
            sources = new int[]{MediaRecorder.AudioSource.VOICE_COMMUNICATION, MediaRecorder.AudioSource.MIC};
        }

        for (int src : sources) {
            try {
                AudioRecord ar = new AudioRecord(
                        src,
                        SAMPLE_RATE,
                        AudioFormat.CHANNEL_IN_MONO,
                        AudioFormat.ENCODING_PCM_16BIT,
                        bufSize
                );
                if (ar.getState() == AudioRecord.STATE_INITIALIZED) {
                    return ar;
                }
                ar.release();
            } catch (IllegalArgumentException ignored) {
            }
        }
        return null;
    }

    private void streamLoop() {
        short[] samples = new short[FRAME_SAMPLES];
        byte[] pcmBytes = new byte[FRAME_SAMPLES * 2];

        while (running) {
            restartRequested = false;
            AudioRecord recorder = null;
            NoiseSuppressor ns = null;
            AcousticEchoCanceler aec = null;
            AutomaticGainControl agc = null;
            Socket socket = null;

            try {
                recorder = createAudioRecord(currentMode);
                if (recorder == null) {
                    notifyState(State.ERROR, 0f, "Không thể khởi tạo micro (kiểm tra quyền RECORD_AUDIO)");
                    updateNotification();
                    Thread.sleep(1500);
                    continue;
                }

                if (MODE_VOICE.equals(currentMode)) {
                    int sessionId = recorder.getAudioSessionId();
                    try {
                        if (NoiseSuppressor.isAvailable()) {
                            ns = NoiseSuppressor.create(sessionId);
                            if (ns != null) ns.setEnabled(true);
                        }
                    } catch (Exception ignored) {}
                    try {
                        if (AcousticEchoCanceler.isAvailable()) {
                            aec = AcousticEchoCanceler.create(sessionId);
                            if (aec != null) aec.setEnabled(true);
                        }
                    } catch (Exception ignored) {}
                    try {
                        if (AutomaticGainControl.isAvailable()) {
                            agc = AutomaticGainControl.create(sessionId);
                            if (agc != null) agc.setEnabled(true);
                        }
                    } catch (Exception ignored) {}
                }

                notifyState(State.WAITING_PC, 0f, "");
                updateNotification();

                socket = new Socket();
                socket.connect(new InetSocketAddress(HOST, PORT), 2000);
                socket.setTcpNoDelay(true);
                activeSocket = socket;

                OutputStream out = socket.getOutputStream();
                byte[] header = new byte[]{
                        'P', 'M', 'I', 'C',
                        (byte) (SAMPLE_RATE & 0xFF),
                        (byte) ((SAMPLE_RATE >> 8) & 0xFF),
                        (byte) ((SAMPLE_RATE >> 16) & 0xFF),
                        (byte) ((SAMPLE_RATE >> 24) & 0xFF),
                        1, 0,   // 1 channel (mono)
                        16, 0   // 16 bits per sample
                };
                out.write(header);
                out.flush();

                recorder.startRecording();
                notifyState(isMuted ? State.MUTED : State.STREAMING, 0f, "");
                updateNotification();

                long lastUiUpdate = 0L;
                while (running && !restartRequested) {
                    int read = recorder.read(samples, 0, FRAME_SAMPLES);
                    if (read <= 0) {
                        continue;
                    }

                    float gain = currentGain;
                    boolean muted = isMuted;
                    double sumSq = 0.0;

                    for (int i = 0; i < read; i++) {
                        int val;
                        if (muted) {
                            val = 0;
                        } else {
                            val = Math.round(samples[i] * gain);
                            if (val > 32767) val = 32767;
                            else if (val < -32768) val = -32768;
                        }
                        pcmBytes[i * 2] = (byte) (val & 0xFF);
                        pcmBytes[i * 2 + 1] = (byte) ((val >> 8) & 0xFF);
                        double norm = val / 32768.0;
                        sumSq += norm * norm;
                    }

                    out.write(pcmBytes, 0, read * 2);

                    long now = System.currentTimeMillis();
                    if (now - lastUiUpdate >= 50) {
                        lastUiUpdate = now;
                        float rms = muted ? 0f : (float) Math.min(1.0, Math.sqrt(sumSq / read) * 2.8);
                        notifyState(muted ? State.MUTED : State.STREAMING, rms, "");
                    }
                }
            } catch (InterruptedException ie) {
                Thread.currentThread().interrupt();
                break;
            } catch (SecurityException se) {
                notifyState(State.ERROR, 0f, "Thiếu quyền ghi âm RECORD_AUDIO");
                updateNotification();
                try {
                    Thread.sleep(1500);
                } catch (InterruptedException ignored) {
                    break;
                }
            } catch (IOException ioe) {
                if (running && !restartRequested) {
                    notifyState(State.WAITING_PC, 0f, "");
                    updateNotification();
                    try {
                        Thread.sleep(1000);
                    } catch (InterruptedException ignored) {
                        break;
                    }
                }
            } finally {
                activeSocket = null;
                if (socket != null) {
                    try { socket.close(); } catch (IOException ignored) {}
                }
                if (recorder != null) {
                    try {
                        if (recorder.getRecordingState() == AudioRecord.RECORDSTATE_RECORDING) {
                            recorder.stop();
                        }
                    } catch (Exception ignored) {}
                    recorder.release();
                }
                if (ns != null) try { ns.release(); } catch (Exception ignored) {}
                if (aec != null) try { aec.release(); } catch (Exception ignored) {}
                if (agc != null) try { agc.release(); } catch (Exception ignored) {}
            }
        }
    }
}
