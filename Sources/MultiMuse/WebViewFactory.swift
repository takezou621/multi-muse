import WebKit
import MultiMuseCore

@MainActor
enum WebViewFactory {
    /// 同じ UUID で WKWebsiteDataStore(forIdentifier:) を二重に作らないためのキャッシュ。
    private static var storeCache: [UUID: WKWebsiteDataStore] = [:]

    static func dataStore(for config: PaneConfig) -> WKWebsiteDataStore {
        if let cached = storeCache[config.dataStoreID] { return cached }
        let store = WKWebsiteDataStore(forIdentifier: config.dataStoreID)
        storeCache[config.dataStoreID] = store
        return store
    }

    static func makeConfiguration(for config: PaneConfig) -> WKWebViewConfiguration {
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = dataStore(for: config)
        // customUserAgent は WebView 単位でポップアップに引き継がれないため使わない。
        configuration.applicationNameForUserAgent = PaneConfig.safariAppName
        configuration.preferences.isElementFullscreenEnabled = true
        configuration.preferences.javaScriptCanOpenWindowsAutomatically = true
        configuration.defaultWebpagePreferences.allowsContentJavaScript = true
        return configuration
    }
}
