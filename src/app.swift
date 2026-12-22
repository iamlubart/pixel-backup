// Pixel Backup — вікно програми, значок у рядку меню і сповіщення.
// Сторінки й бекап робить локальний сервер (dashboard.py); тут лише оболонка навколо нього.
import AppKit
import WebKit
import UserNotifications

let PORT = 8777
let BASE = "http://127.0.0.1:\(PORT)"
let RES = Bundle.main.resourcePath!
let INSTAGRAM = "https://www.instagram.com/iamlubart/"
let DONATE = "https://send.monobank.ua/jar/6WUFX7Mb1"

// Переклад: словник із assets/i18n.json (той самий, що й для сторінок). Мову задає сторінка (lang:xx).
let LANGS = ["uk", "en", "pl", "de", "es", "fr", "pt", "it"]
var TR: [String: String] = [:]
var CUR = ""
func T(_ s: String) -> String { TR[s] ?? s }
func loadLang(_ l: String) {
    TR = [:]
    guard l != "uk", let d = try? Data(contentsOf: URL(fileURLWithPath: RES + "/assets/i18n.json")),
          let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any],
          let tr = j["tr"] as? [String: Any], let m = tr[l] as? [String: String] else { return }
    TR = m
}
func startLang() -> String {
    if let l = UserDefaults.standard.string(forKey: "lang"), LANGS.contains(l) { return l }
    let sys = String((Locale.preferredLanguages.first ?? "en").prefix(2))
    return LANGS.contains(sys) ? sys : "en"
}

func fmtTime(_ sec: Double) -> String {
    let m = Int(sec / 60)
    return m >= 60 ? "\(m / 60) \(T("год")) \(m % 60) \(T("хв"))" : "\(m) \(T("хв"))"
}

final class App: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
    var window: NSWindow!
    var web: WKWebView!
    var item: NSStatusItem!
    var runItem: NSMenuItem!
    var infoItem: NSMenuItem!
    var timer: Timer?
    var notifyOK = false

    // стан для сповіщень
    var wasRunning: Bool?
    var batNotified = false
    var attnShown = Set<String>()
    var eventsSeen = Set<String>()
    var eventsPrimed = false
    var phoneItem: NSMenuItem!
    var hotCount = 0
    var hotNotified = false
    var slowSince: Date?
    var idleNotified = false
    var phoneLostSince: Date?
    var phoneNotified = false
    var lastErrors = 0
    var serverFails = 0
    var restarting = false
    var portTold = false

    func applicationDidFinishLaunching(_ n: Notification) {
        CUR = startLang(); loadLang(CUR)
        buildMenu()
        buildWindow()
        buildStatusItem()
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { ok, _ in
            self.notifyOK = ok
        }
        DispatchQueue.global().async {
            self.startServer()
            DispatchQueue.main.async {
                self.web.load(URLRequest(url: URL(string: BASE + "/")!))
                self.poll()
                self.timer = Timer.scheduledTimer(withTimeInterval: 10, repeats: true) { _ in self.poll() }
            }
        }
    }

    // Запускає сервер, якщо він ще не працює (той самий скрипт, що й раніше, без відкриття браузера).
    func startServer() {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/bash")
        p.arguments = [RES + "/start_server.sh"]
        var env = ProcessInfo.processInfo.environment
        env["PB_NO_BROWSER"] = "1"
        p.environment = env
        try? p.run()
        p.waitUntilExit()
        if p.terminationStatus == 3 && !portTold {       // порт зайняла чужа програма: її сторінку не показуємо як свою
            portTold = true
            DispatchQueue.main.async {
                let a = NSAlert()
                a.messageText = T("Порт 8777 зайняла інша програма")
                a.informativeText = T("Закрийте її та відкрийте Pixel Backup ще раз.")
                a.runModal()
                exit(0)
            }
            Thread.sleep(forTimeInterval: 3600)
        }
    }

    func buildWindow() {
        let cfg = WKWebViewConfiguration()
        cfg.userContentController.add(self, name: "pb")   // кнопка «Закрити програму» на сторінці
        web = WKWebView(frame: .zero, configuration: cfg)
        web.navigationDelegate = self
        web.uiDelegate = self
        web.setValue(false, forKey: "drawsBackground")   // без білого спалаху до завантаження
        // фіксований розмір вікна: сторінка зроблена під 1240×1000; на меншому екрані — пропорційно менше
        let vis = (NSScreen.main ?? NSScreen.screens[0]).visibleFrame
        let k = min(1.0, vis.width / 1120.0, (vis.height - 32) / 900.0)
        let fixedSize = NSSize(width: (1120 * k).rounded(), height: (900 * k).rounded())
        window = NSWindow(contentRect: NSRect(origin: .zero, size: fixedSize),
                          styleMask: [.titled, .closable, .miniaturizable],
                          backing: .buffered, defer: false)
        window.title = "Pixel Backup"
        window.titlebarAppearsTransparent = true   // темний рядок заголовка в тон сторінці
        window.backgroundColor = NSColor(red: 0x10 / 255.0, green: 0x11 / 255.0, blue: 0x19 / 255.0, alpha: 1)
        window.appearance = NSAppearance(named: .darkAqua)
        window.contentView = web
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.setFrameAutosaveName("PixelBackupMain")
        if !window.setFrameUsingName("PixelBackupMain") { window.center() }
        window.setContentSize(fixedSize)   // збережене раніше положення лишаємо, розмір — завжди фіксований
        let z = UserDefaults.standard.double(forKey: "zoom")
        web.pageZoom = z > 0 ? z : 1
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    // Масштаб сторінки (⌘+ / ⌘− / ⌘0), запамʼятовується між запусками.
    func setZoom(_ z: Double) {
        let v = min(1.6, max(0.6, (z * 20).rounded() / 20))
        web.pageZoom = v
        UserDefaults.standard.set(v, forKey: "zoom")
    }
    @objc func zoomIn() { setZoom(web.pageZoom + 0.1) }
    @objc func zoomOut() { setZoom(web.pageZoom - 0.1) }
    @objc func zoomReset() { setZoom(1) }

    func userContentController(_ c: WKUserContentController, didReceive m: WKScriptMessage) {
        guard let b = m.body as? String else { return }
        if b == "quit" { NSApp.terminate(nil) }
        if b == "mini:on" { setMini(true) }
        if b == "mini:off" { setMini(false) }
        if b.hasPrefix("lang:") {
            let l = String(b.dropFirst(5))
            guard LANGS.contains(l), l != CUR else { return }
            CUR = l; UserDefaults.standard.set(l, forKey: "lang")
            loadLang(l); buildMenu(); buildStatusMenu(); poll()
        }
    }

    // Міні-вікно: маленький прямокутник поверх усіх вікон, щоб стежити за бекапом.
    var mini = false
    var fullFrame = NSRect.zero
    let miniSize = NSSize(width: 280, height: 122)
    func setMini(_ on: Bool) {
        guard on != mini else { return }
        mini = on
        if on {
            fullFrame = window.frame
            window.setFrameAutosaveName("")
            let vis = (window.screen ?? NSScreen.main ?? NSScreen.screens[0]).visibleFrame
            var r = window.frameRect(forContentRect: NSRect(origin: .zero, size: miniSize))
            let d = UserDefaults.standard
            if d.object(forKey: "miniX") != nil, vis.contains(NSPoint(x: d.double(forKey: "miniX") + 20, y: d.double(forKey: "miniY") + 20)) {
                r.origin = NSPoint(x: d.double(forKey: "miniX"), y: d.double(forKey: "miniY"))
            } else {
                r.origin = NSPoint(x: vis.maxX - r.width - 16, y: vis.maxY - r.height - 16)   // правий верхній кут
            }
            window.level = .floating
            window.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
            web.pageZoom = 1
            web.load(URLRequest(url: URL(string: BASE + "/mini")!))
            window.setFrame(r, display: true, animate: true)
        } else {
            window.level = .normal
            window.collectionBehavior = []
            let z = UserDefaults.standard.double(forKey: "zoom")
            web.pageZoom = z > 0 ? z : 1
            web.load(URLRequest(url: URL(string: BASE + "/")!))
            window.setFrame(fullFrame, display: true, animate: true)
            window.setFrameAutosaveName("PixelBackupMain")
        }
        window.makeKeyAndOrderFront(nil)
    }
    func windowDidMove(_ n: Notification) {
        guard mini else { return }
        UserDefaults.standard.set(window.frame.origin.x, forKey: "miniX")
        UserDefaults.standard.set(window.frame.origin.y, forKey: "miniY")
    }

    func showWindow(path: String? = nil) {
        if mini && path != nil { setMini(false) }
        if let p = path { web.load(URLRequest(url: URL(string: BASE + p)!)) }
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    // Зовнішні посилання — у звичайному браузері, сторінки програми — у вікні.
    func webView(_ w: WKWebView, decidePolicyFor a: WKNavigationAction, decisionHandler h: @escaping (WKNavigationActionPolicy) -> Void) {
        if let u = a.request.url, u.host != "127.0.0.1", u.host != "localhost", u.scheme?.hasPrefix("http") == true {
            NSWorkspace.shared.open(u); h(.cancel); return
        }
        // у міні-вікні — лише сторінка /mini: якщо сервер саме перезапускався, WebKit міг перезавантажити
        // попередню сторінку («Прогрес») у маленьке вікно
        if mini, a.targetFrame?.isMainFrame != false, let u = a.request.url, u.path != "/mini" {
            h(.cancel)
            DispatchQueue.main.async { self.web.load(URLRequest(url: URL(string: BASE + "/mini")!)) }
            return
        }
        h(.allow)
    }

    func webView(_ w: WKWebView, createWebViewWith c: WKWebViewConfiguration, for a: WKNavigationAction, windowFeatures f: WKWindowFeatures) -> WKWebView? {
        if let u = a.request.url { NSWorkspace.shared.open(u) }
        return nil
    }

    func webView(_ w: WKWebView, runJavaScriptAlertPanelWithMessage m: String, initiatedByFrame f: WKFrameInfo, completionHandler h: @escaping () -> Void) {
        let a = NSAlert(); a.messageText = T(m); a.runModal(); h()
    }

    func webView(_ w: WKWebView, runJavaScriptConfirmPanelWithMessage m: String, initiatedByFrame f: WKFrameInfo, completionHandler h: @escaping (Bool) -> Void) {
        let a = NSAlert(); a.messageText = T(m); a.addButton(withTitle: "OK"); a.addButton(withTitle: T(T("Скасувати")))
        h(a.runModal() == .alertFirstButtonReturn)
    }

    // Сервер ще не піднявся — пробуємо ще раз.
    func webView(_ w: WKWebView, didFailProvisionalNavigation n: WKNavigation!, withError e: Error) {
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) {
            if self.mini { w.load(URLRequest(url: URL(string: BASE + "/mini")!)) } else { w.reload() }
        }
    }

    // Закрили вікно — програма й бекап працюють далі; значок у Dock відкриває знову.
    func applicationShouldTerminateAfterLastWindowClosed(_ s: NSApplication) -> Bool { false }

    func applicationShouldHandleReopen(_ s: NSApplication, hasVisibleWindows v: Bool) -> Bool {
        showWindow(); return true
    }

    func applicationShouldTerminate(_ s: NSApplication) -> NSApplication.TerminateReply {
        guard wasRunning == true else { return .terminateNow }
        let a = NSAlert()
        a.messageText = T("Бекап зараз іде")
        a.informativeText = T("Можна вийти й залишити бекап працювати у фоні (без вікна і значка) або зупинити його. Після зупинки наступний запуск продовжить з того ж місця.")
        a.addButton(withTitle: T("Залишити бекап у фоні"))
        a.addButton(withTitle: T("Зупинити бекап і вийти"))
        a.addButton(withTitle: T("Скасувати"))
        switch a.runModal() {
        case .alertFirstButtonReturn: return .terminateNow
        case .alertSecondButtonReturn:
            post("/api/stop", timeout: 45) { _ in DispatchQueue.main.async { NSApp.reply(toApplicationShouldTerminate: true) } }
            return .terminateLater
        default: return .terminateCancel
        }
    }

    // MARK: меню

    func buildMenu() {
        let main = NSMenu()
        let appM = NSMenu()
        appM.addItem(withTitle: T("Про Pixel Backup"), action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appM.addItem(.separator())
        appM.addItem(mk("Налаштування…", #selector(openSetup), ","))
        appM.addItem(.separator())
        appM.addItem(withTitle: T("Сховати Pixel Backup"), action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appM.addItem(withTitle: T("Вийти з Pixel Backup"), action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        add(main, "Pixel Backup", appM)

        let edit = NSMenu(title: T("Редагування"))
        edit.addItem(withTitle: T("Скопіювати"), action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: T("Вставити"), action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: T("Виділити все"), action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        add(main, "Редагування", edit)

        let view = NSMenu(title: T("Вигляд"))
        view.addItem(mk("Прогрес", #selector(openProgress), "1"))
        view.addItem(mk("Файли", #selector(openFiles), "2"))
        view.addItem(mk("Налаштування", #selector(openSetup), "3"))
        view.addItem(.separator())
        view.addItem(mk("Оновити", #selector(reload), "r"))
        view.addItem(.separator())
        view.addItem(mk("Збільшити", #selector(zoomIn), "+"))
        let zi2 = mk("Збільшити", #selector(zoomIn), "="); zi2.isAlternate = false; zi2.isHidden = true; zi2.allowsKeyEquivalentWhenHidden = true
        view.addItem(zi2)
        view.addItem(mk("Зменшити", #selector(zoomOut), "-"))
        view.addItem(mk("Реальний розмір", #selector(zoomReset), "0"))
        add(main, "Вигляд", view)

        let win = NSMenu(title: T("Вікно"))
        win.addItem(withTitle: T("Згорнути"), action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        win.addItem(withTitle: T("Закрити"), action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        add(main, "Вікно", win)
        let help = NSMenu(title: T("Допомога"))
        help.addItem(mk("Instagram автора — @iamlubart", #selector(openInstagram), ""))
        help.addItem(mk("♥ Підтримати на банку", #selector(openDonate), ""))
        add(main, "Допомога", help)
        NSApp.mainMenu = main
        NSApp.windowsMenu = win
    }

    func add(_ main: NSMenu, _ title: String, _ sub: NSMenu) {
        let it = NSMenuItem(title: T(title), action: nil, keyEquivalent: "")
        it.submenu = sub; main.addItem(it)
    }

    func mk(_ t: String, _ s: Selector, _ k: String) -> NSMenuItem {
        let it = NSMenuItem(title: T(t), action: s, keyEquivalent: k); it.target = self; return it
    }

    @objc func openInstagram() { NSWorkspace.shared.open(URL(string: INSTAGRAM)!) }
    @objc func openDonate() { NSWorkspace.shared.open(URL(string: DONATE)!) }
    @objc func openProgress() { showWindow(path: "/") }
    @objc func openSetup() { showWindow(path: "/setup") }
    @objc func openFiles() { showWindow(path: "/files") }
    @objc func reload() { web.reload() }
    @objc func toggleRun() {
        let path = wasRunning == true ? "/api/stop" : "/api/start"
        runItem.isEnabled = false
        post(path, timeout: 45) { msg in
            DispatchQueue.main.async {
                self.runItem.isEnabled = true
                if let m = msg, !m.isEmpty, path == "/api/start", m != "Бекап запущено." {
                    let a = NSAlert(); a.messageText = m.components(separatedBy: "\n").map(T).joined(separator: "\n\n"); a.runModal()
                    if m.contains("\n") { self.openSetup() }
                }
                self.poll(); self.web.reload()
            }
        }
    }

    // MARK: рядок меню

    func buildStatusItem() {
        item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        item.button?.title = "Pixel …"
        buildStatusMenu()
    }

    func buildStatusMenu() {
        let m = NSMenu()
        infoItem = NSMenuItem(title: T("З’єднуюсь…"), action: nil, keyEquivalent: "")
        infoItem.isEnabled = false
        m.addItem(infoItem)
        phoneItem = NSMenuItem(title: "", action: nil, keyEquivalent: "")
        phoneItem.isEnabled = false
        phoneItem.isHidden = true
        m.addItem(phoneItem)
        m.addItem(.separator())
        m.addItem(mk("Відкрити Pixel Backup", #selector(openProgress), ""))
        m.addItem(mk("Налаштування…", #selector(openSetup), ""))
        runItem = mk(wasRunning == false ? "Почати бекап" : "Зупинити бекап", #selector(toggleRun), "")
        m.addItem(runItem)
        m.addItem(.separator())
        m.addItem(mk("♥ Підтримати на банку", #selector(openDonate), ""))
        m.addItem(.separator())
        let q = NSMenuItem(title: T("Вийти"), action: #selector(NSApplication.terminate(_:)), keyEquivalent: "")
        m.addItem(q)
        item.menu = m
    }

    func poll() {
        var r = URLRequest(url: URL(string: BASE + "/api/status")!)
        r.timeoutInterval = 15
        URLSession.shared.dataTask(with: r) { data, _, _ in
            guard let d = data, let s = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else {
                DispatchQueue.main.async {
                    self.item.button?.title = "Pixel —"; self.infoItem.title = T("Сервер програми не відповідає — перезапускаю…")
                    self.serverFails += 1
                    if self.serverFails >= 3 && !self.restarting {
                        self.restarting = true
                        DispatchQueue.global().async {
                            self.startServer()
                            DispatchQueue.main.async { self.restarting = false; self.serverFails = 0; self.web.reload() }
                        }
                    }
                }
                return
            }
            DispatchQueue.main.async { self.serverFails = 0; self.update(s) }
        }.resume()
    }

    func num(_ v: Any?) -> Double { (v as? NSNumber)?.doubleValue ?? 0 }

    func update(_ s: [String: Any]) {
        let running = (s["running"] as? Bool) ?? false
        let finished = (s["finished"] as? Bool) ?? false
        let total = num(s["total_bytes"]), done = num(s["done_bytes"])
        let pct = total > 0 ? done / total * 100 : 0
        let phone = s["phone"] as? [String: Any] ?? [:]
        let connected = (phone["connected"] as? Bool) ?? false
        let up = num(phone["up"])            // байт/с з телефона зараз
        let errors = Int(num(s["error_count"]))

        let pctS = String(format: "%.1f%%", pct)
        if finished {
            item.button?.title = !running && s["phone_sync"] is [String: Any] ? "Pixel ⏸" : "Pixel ✓"
        } else if !running {
            item.button?.title = "Pixel ⏸ \(pctS)"
        } else {
            item.button?.title = up >= 50_000 ? "Pixel \(pctS) · \(String(format: "%.1f", up / 1e6)) \(T("МБ/с"))" : "Pixel \(pctS) · \(T("стоїть"))"
        }
        var info = "\(T("Завантажено")) \(pctS)"
        if let eta = s["eta"] as? NSNumber, running, eta.doubleValue > 0 {
            let h = Int(eta.doubleValue / 3600)
            info += " · \(T("до кінця")) ≈ " + (h >= 24 ? "\(h / 24) \(T("д")) \(h % 24) \(T("год"))" : "\(h) \(T("год"))")
        }
        if finished { info = T("Усе в Google Фото") }
        if !connected { info += " · " + T("телефон не на зв’язку") }
        infoItem.title = info
        if let ps = s["phone_sync"] as? [String: Any], let t = ps["text"] as? String {
            var line = T(t)
            if let w = (ps["waiting"] as? NSNumber)?.intValue, w > 0 { line += " · " + T("у черзі") + " \(w)" }
            phoneItem.title = line; phoneItem.isHidden = false
        } else { phoneItem.isHidden = true }
        // події: скопійовано з телефона, вивантажено в Google Фото — показуємо як сповіщення (без старих після запуску)
        if let ev = s["events"] as? [[String: Any]] {
            for e in ev {
                guard let id = e["id"] as? String else { continue }
                if eventsPrimed && !eventsSeen.contains(id) { notify(T(e["title"] as? String ?? ""), T(e["body"] as? String ?? "")) }
                eventsSeen.insert(id)
            }
            eventsPrimed = true
        }
        runItem.title = T(running ? "Зупинити бекап" : "Почати бекап")

        // сповіщення
        if let was = wasRunning, was, !running, !finished {
            notify(T("Бекап зупинився"), T("Відкрийте Pixel Backup, щоб подивитись причину або запустити знову."))
        }
        // «Бекап завершено» надсилає сервер подією (один раз), тут не дублюємо
        if running && !finished && connected && up < 50_000 {
            if slowSince == nil { slowSince = Date() }
            if !idleNotified, let t = slowSince, Date().timeIntervalSince(t) > 600 {
                notify(T("Вивантаження стоїть"), T("Телефон нічого не надсилає вже") + " \(fmtTime(Date().timeIntervalSince(t))). " + T("Програма пробує виправити сама."))
                idleNotified = true
            }
        } else {
            if idleNotified, !finished, let t = slowSince { notify(T("Вивантаження відновилось"), T("Простій тривав") + " \(fmtTime(Date().timeIntervalSince(t))).") }
            slowSince = nil; idleNotified = false
        }
        if running && !finished && !connected {
            if phoneLostSince == nil { phoneLostSince = Date() }
            if !phoneNotified, let t = phoneLostSince, Date().timeIntervalSince(t) > 120 {
                notify(T("Телефон не на зв’язку"), T("Перевірте USB-кабель і чи увімкнений телефон."))
                phoneNotified = true
            }
        } else {
            phoneLostSince = nil; phoneNotified = false
        }
        // батарея: телефон не на зарядці й скоро сяде
        let charging = (phone["charging"] as? Bool) ?? true
        let bat = phone["battery"] as? NSNumber, left = phone["left_min"] as? NSNumber
        if running && connected && !charging, let b = bat?.intValue, b < 30 || (left?.doubleValue ?? 999) < 60 {
            if !batNotified {
                var body = T("Батарея") + " \(b)%"
                if let l = left?.doubleValue { body += " — " + T("вистачить") + " ≈ " + fmtTime(l * 60) }
                notify(T("Телефон не заряджається"), body + ". " + T("Поставте його на зарядку, інакше бекап зупиниться."))
                batNotified = true
            }
        } else if charging { batNotified = false }
        if errors >= 5 && errors > lastErrors && lastErrors < 5 {
            notify(T("Багато помилок"), T("Помилок за останні години:") + " \(errors). " + T("Подивіться журнал у програмі."))
        }
        lastErrors = errors
        // що має зробити користувач (рушій сам виявив і не може виправити)
        if let att = s["attention"] as? [[String: Any]] {
            var now = Set<String>()
            for a in att {
                guard let id = a["id"] as? String, let t = a["title"] as? String else { continue }
                let key = id + "|" + t
                now.insert(key)
                if !attnShown.contains(key) { notify(T(t), T(a["body"] as? String ?? "")) }
            }
            attnShown = now
        }
        // перегрів телефона: кілька перевірок поспіль ≥ 45 °C
        if running, let tc = (phone["temp"] as? NSNumber)?.doubleValue, tc >= 45 {
            hotCount += 1
            if hotCount >= 6 && !hotNotified {
                notify(T("Телефон перегрівся"), T("Температура") + String(format: " %.0f °C. ", tc) + T("Зніміть чохол і поставте телефон у прохолодне місце або біля вентилятора."))
                hotNotified = true
            }
        } else if let tc = (phone["temp"] as? NSNumber)?.doubleValue, tc < 42 {
            hotCount = 0; hotNotified = false
        }
        wasRunning = running
    }

    func notify(_ title: String, _ body: String) {
        // лише сповіщення самої програми; через AppleScript не шлемо — клік по такому відкриває «Редактор скриптів»
        guard notifyOK, !title.isEmpty else { return }
        let c = UNMutableNotificationContent()
        c.title = title; c.body = body; c.sound = .default
        UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: UUID().uuidString, content: c, trigger: nil))
    }

    func post(_ path: String, timeout: Double, done: @escaping (String?) -> Void) {
        var r = URLRequest(url: URL(string: BASE + path)!)
        r.httpMethod = "POST"
        r.timeoutInterval = timeout
        r.setValue(BASE, forHTTPHeaderField: "Origin")
        r.setValue("application/json", forHTTPHeaderField: "Content-Type")
        r.httpBody = "{}".data(using: .utf8)
        URLSession.shared.dataTask(with: r) { d, _, _ in
            let msg = d.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }?["msg"] as? String
            done(msg)
        }.resume()
    }
}

let app = NSApplication.shared
let delegate = App()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
