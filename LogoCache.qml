import QtQuick
import Quickshell
import Quickshell.Io

// Logo proxy: every logo the UI shows is fetched by fetch_scores.py --logo,
// which validates the initial URL and every redirect hop against the image
// allowlist and caps the body at 2 MiB. QML only ever reads the local file the
// helper writes, so Qt's own redirect-following loader never touches the
// network. Panel sources are gated on the panel being open; the bar is allowed
// to request its two crests while closed, as the finding intended.
Item {
  id: cache
  property string helperPath: ""
  property bool panelOpen: false
  // Exact host match, no suffix rule. Kept in sync with LOGO_HOSTS in
  // fetch_scores.py by tests/test_security_bounds.py.
  readonly property var allowedHosts: ["a.espncdn.com"]
  property var sources: ({})
  property var queue: []
  property string activeUrl: ""
  property bool activeAllowClosed: false
  readonly property bool busy: logoProc.running
  signal fetched(string url, string source)

  function approvedHost(url) {
    var text = String(url === undefined || url === null ? "" : url)
    if (text.length === 0 || text.length > 2048) return false
    // Parse, do not pattern-match: QUrl/URL resolves userinfo and ports, so
    // https://a.espncdn.com:443@evil.tld/x has hostname "evil.tld" and is
    // refused. Exact host, https only, no userinfo, port 443 or omitted.
    try {
      var parsed = new URL(text)
      if (parsed.protocol !== "https:") return false
      if (parsed.username !== "" || parsed.password !== "") return false
      if (parsed.port !== "" && parsed.port !== "443") return false
      return cache.allowedHosts.indexOf(parsed.hostname.toLowerCase()) !== -1
    } catch (e) {
      return false
    }
  }

  function wouldRequest(url, allowWhileClosed) {
    return cache.approvedHost(url) && (cache.panelOpen || allowWhileClosed)
  }

  // Pure query for bindings: the local file already cached for this url, or
  // "". It reads only sources/panelOpen and writes nothing, so a `visible:`
  // or `source:` binding on it cannot re-enter itself. source() below is the
  // fetching call: it enqueues, and a binding that read cache.queue while
  // enqueue wrote it is exactly the loop the shell reported as "Binding loop
  // detected for property visible".
  function cached(url, allowWhileClosed) {
    var text = String(url === undefined || url === null ? "" : url)
    if (!cache.wouldRequest(text, allowWhileClosed === true)) return ""
    return cache.sources[text] || ""
  }

  // Start a fetch. Call it from an event, never from a binding.
  function source(url, allowWhileClosed) {
    var text = String(url === undefined || url === null ? "" : url)
    if (!cache.wouldRequest(text, allowWhileClosed)) return ""
    if (cache.sources[text]) return cache.sources[text]
    cache.enqueue(text, allowWhileClosed)
    return ""
  }

  function enqueue(url, allowWhileClosed) {
    if (cache.activeUrl === url) return
    for (var i = 0; i < cache.queue.length; i++) {
      if (cache.queue[i].url === url) return
    }
    cache.queue = cache.queue.concat([{ url: url, allow: allowWhileClosed }])
    cache.pump()
  }

  function pump() {
    if (logoProc.running || cache.queue.length === 0) return
    var next = cache.queue[0]
    cache.queue = cache.queue.slice(1)
    if (!cache.wouldRequest(next.url, next.allow)) {
      cache.pump()
      return
    }
    cache.activeUrl = next.url
    cache.activeAllowClosed = next.allow
    logoProc.command = ["python3", cache.helperPath, "--logo", next.url]
    logoProc.running = true
  }

  // On close, drop queued panel logos and stop the panel fetch in flight.
  // Bar requests carry allow: true and are left alone.
  function cancelPanelRequests() {
    cache.queue = cache.queue.filter(function (entry) { return entry.allow })
    if (logoProc.running && !cache.activeAllowClosed) {
      logoProc.running = false
      cache.activeUrl = ""
      logoKillTimer.restart()
    }
  }

  function pruneCache() {
    if (!cache.panelOpen || cache.helperPath === "") return
    if (!pruneProc.running) pruneProc.running = true
  }

  onPanelOpenChanged: {
    if (cache.panelOpen) cache.pruneCache()
    else cache.cancelPanelRequests()
  }

  Process {
    id: logoProc
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        var url = cache.activeUrl
        if (url === "") return
        try {
          var payload = JSON.parse(String(text || "").slice(0, 4096) || "{}")
          if (payload.path) {
            var next = Object.assign({}, cache.sources)
            next[url] = encodeURI("file://" + payload.path)
            cache.sources = next
            cache.fetched(url, next[url])
          } else {
            console.warn("live-scores: logo failed", url, String(payload.error || "").slice(0, 120))
          }
        } catch (e) {
          console.warn("live-scores: logo helper parse error")
        }
      }
    }
    stderr: StdioCollector {
      waitForEnd: true
      onStreamFinished: if ((text || "").trim() !== "") console.warn("live-scores logo:", text.trim().slice(0, 200))
    }
    onExited: {
      logoProc.running = false
      cache.activeUrl = ""
      cache.activeAllowClosed = false
      cache.pump()
    }
  }

  // Opening the panel is also the cache-maintenance point: drop old images
  // and keep the directory bounded. The helper owns the 0700 dir and names.
  Process {
    id: pruneProc
    command: ["python3", cache.helperPath, "--prune-logos"]
    stderr: StdioCollector {
      waitForEnd: true
      onStreamFinished: if ((text || "").trim() !== "") console.warn("live-scores prune:", text.trim().slice(0, 200))
    }
  }

  Timer {
    id: logoKillTimer
    interval: 2000
    repeat: false
    onTriggered: if (logoProc.running) logoProc.signal(9)
  }
}
