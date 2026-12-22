package xyz.yuchenhub.quickdrop;

public final class Config {
    // Injected at cloud build time via GitHub Actions secret QUICKDROP_SERVER_URL
    public static final String DEFAULT_SERVER_URL = "__QUICKDROP_SERVER_URL__";
    public static final int VERSION_CODE = 1;
    public static final String VERSION_NAME = "1.0.0";
    public static final String FILE_PROVIDER_AUTHORITY = "xyz.yuchenhub.quickdrop.apkprovider";
    public static final int MOBILE_CHUNK_BYTES = 2 * 1024 * 1024; // 2 MB chunks for 4G/5G resilience

    private Config() {}
}
