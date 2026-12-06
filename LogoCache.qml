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
    // Port is pinned to 443 (or omitted) and a user@ component is rejected:
    // https://a.espncdn.com:8443/x and https://a.espncdn.com@evil/x must not
    // pass the first-URL check while the helper rejects them.
    var match = text.match(/^https:\/\/([A-Za-z0-9.-]+)(?::443)?(?:[/?#]|$)/)
    if (!match) return false
    return cache.allowedHosts.indexOf(match[1].toLowerCase()) !== -1
  }

  function wouldRequest(url, allowWhileClosed) {
    return cache.approvedHost(url) && (cache.panelOpen || allowWhileClosed)
  }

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

  onPanelOpenChanged: if (!cache.panelOpen) cache.cancelPanelRequests()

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

  Timer {
    id: logoKillTimer
    interval: 2000
    repeat: false
    onTriggered: if (logoProc.running) logoProc.signal(9)
  }
}
