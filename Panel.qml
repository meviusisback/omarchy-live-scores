import QtQuick
import QtQuick.Controls
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "ActiveMark.js" as ActiveMark
import "MarkStates.js" as MarkStates

// Live Scores: favorite teams, live.
// Bar: logos + score during a live match, a ball otherwise.
// Panel: FlashScore-style stats, upcoming matches, results,
// news and a Teams tab to pick favorites.
// Data: ESPN public API (no key), refreshed every refreshIntervalSec.
Panel {
  id: root
  moduleName: "meviusisback.live-scores"
  ipcTarget: "meviusisback.live-scores"
  manageIpc: false

  implicitWidth: Math.max(liveItem.implicitWidth, idleButton.implicitWidth)
  implicitHeight: Math.max(liveItem.implicitHeight, idleButton.implicitHeight)

  readonly property color urgent: bar ? bar.urgent : Commons.Color.urgent
  // The surface the slot is drawn on, built only when the bar is one this
  // plugin can name: not transparent, and at least 0.99 opaque. Two cases hide
  // here and they are not one. A CLEAR bar is detectable — the shell sets
  // transparent for background "none" (plugins/bar/Bar.qml:841), or a fill is
  // configured below full alpha — and leaves no nameable surface, so the marks
  // fall back to the bar ink. A GLASSY bar is not detectable at all: Bar.qml:845
  // keeps it a separate flag and :126/:2172 paint it at min(alpha, 0.35) while
  // the facade still reports the theme's opaque background, so this samples a
  // colour the bar never paints. That is the residue, not a solved case.
  // Copied with ActiveMark.js from ente-auth 062144b (BarWidget.qml:37-38).
  readonly property color barSurface: bar && !bar.transparent && bar.background.a >= 0.99 ? bar.background : "transparent"
  // Live mark: the theme urgent, walked toward the bar ink until it holds
  // 4.5:1 on that surface (the raw urgent is 1.02:1 on frost's pale bar), and
  // the ink where the surface cannot be sampled. ActiveMark.js, copied
  // verbatim from ente-auth 062144b.
  readonly property color barUrgent: ActiveMark.derive(urgent, barForeground, barSurface)
  // The quiet end of the same change: the ink walked toward the surface, as far
  // as the floor allows. Same floor and surface rule, in this plugin's own
  // MarkStates.js, so the reference file stays byte-identical.
  readonly property color barDim: MarkStates.dimMark(barForeground, barSurface)
  // Panel text sits on the panel's own surface, not on the bar, so it keeps
  // the theme foreground and does not follow the bar.
  readonly property color foreground: Commons.Color.foreground
  readonly property color dim: Qt.darker(foreground, 1.5)
  readonly property color accent: Commons.Color.accent
  // The goal bump's accent on the bar: the theme accent, walked toward the bar
  // ink until it holds the same 4.5:1 floor on the bar surface the slot is drawn
  // on -- the same derivation as barUrgent, and the same fall-back to the ink
  // when the bar has no nameable surface. No literal colour, and nothing mixed
  // from a screen capture.
  readonly property color barGoalAccent: ActiveMark.derive(Commons.Color.accent, barForeground, barSurface)
  // The panel card the rows are drawn on. A row is not on that card alone: the
  // selected row paints 14% accent over it (see the row Rectangle below), so the
  // goal accent is derived per row against the backdrop that row really has.
  readonly property color panelCard: Commons.Color.popups.background
  function rowSurface(selected) {
    // 14% of the accent over the opaque card is the row's surface: the row paints
    // Qt.rgba(accent…, 0.14), and compositing that over an opaque card is a
    // linear blend. MarkStates.rowSurface() rounds the blend down one 8-bit
    // level, because that is what the compositor paints (the float mix #d2def5
    // is #d1ddf4 on screen), so the accent clears the floor on the surface that
    // is really there and not on the ideal one.
    return selected
      ? MarkStates.rowSurface(root.panelCard, root.accent, 0.14)
      : root.panelCard
  }
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family

  // ----------------------------------------------------------- fetch guards
  // The helper caps its own stdout; the shell caps what it keeps as a second
  // layer and stops a process that crosses the cap anyway. Nothing about a
  // provider payload is allowed to grow without a bound in QML.
  readonly property int maxHelperOutputChars: 1048576
  // One shared logo rule for the bar and the panel. It never returns a remote
  // URL: the helper validates and caches the image, and this returns only the
  // local file it wrote. The host check lives in LogoCache.approvedHost (URL
  // parser, exact host, https, no userinfo, port 443 only).
  //
  // This is a QUERY, for `visible:`/`source:` bindings: it reads the cache and
  // never fetches. LogoCache.source() is not a query — it enqueues into
  // cache.queue — so a binding that called it read a property it then wrote:
  // pump() drains the queue, the binding re-runs, enqueues again, and the shell
  // logs "Binding loop detected for property visible". Fetches start from
  // requestLogo(), called by requestLogos() on data/panel events.
  function cachedLogoSource(url, allowWhileClosed) {
    if (!logoCache.approvedHost(url)) return ""
    return logoCache.cached(url, allowWhileClosed === true)
  }
  // The only way a logo fetch starts. Never call it from a binding.
  function requestLogo(url, allowWhileClosed) {
    if (!logoCache.approvedHost(url)) return
    logoCache.source(url, allowWhileClosed === true)
  }
  // Fetch what the current view draws, at the moments it changes: board data
  // landing, the panel opening, the team search changing. Same logos at the
  // same moments as the bindings used to request, just outside a binding.
  function requestLogos() {
    var bar = root.barMatch
    if (bar && bar.home && bar.away) {
      root.requestLogo(bar.home.logo, true)
      root.requestLogo(bar.away.logo, true)
    }
    var i
    var live = (root.liveMatches || []).slice(0, 10)
    for (i = 0; i < live.length; i++) {
      if (!live[i] || !live[i].home || !live[i].away) continue
      root.requestLogo(live[i].home.logo)
      root.requestLogo(live[i].away.logo)
    }
    var results = (root.visibleResults || []).slice(0, 3)
    for (i = 0; i < results.length; i++) {
      if (!results[i] || !results[i].home || !results[i].away) continue
      root.requestLogo(results[i].home.logo)
      root.requestLogo(results[i].away.logo)
    }
    var hits = root.searchHits || []
    for (i = 0; i < hits.length; i++) if (hits[i]) root.requestLogo(hits[i].logo)
  }
  // Panel-only state is only applied while the panel is open, and only for
  // the open epoch that started the request. The bar state is applied always.
  property int panelEpoch: 0
  property bool panelDirty: true
  property bool teamsDirty: true
  property int summaryPanelEpoch: 0
  property int teamsPanelEpoch: 0
  property int boardPanelEpoch: 0

  // ---------------------------------------------------------------- settings
  readonly property string favSetting: String(setting("favoriteTeams", "inter,milan,juventus,napoli,roma,lazio"))
  readonly property var favIds: favSetting.split(",").map(function (s) { return s.trim().toLowerCase() }).filter(function (s) { return s !== "" })
  readonly property string leaguesSetting: String(setting("leagues", "soccer/ita.1,soccer/eng.1,soccer/esp.1,soccer/ger.1,soccer/fra.1,soccer/ned.1,soccer/por.1,soccer/uefa.champions,soccer/uefa.europa,soccer/uefa.euro,soccer/uefa.nations,basketball/nba,hockey/nhl"))
  readonly property int refreshIntervalSec: Math.min(600, Math.max(30, Number(setting("refreshIntervalSec", 90)) || 90))
  // Results the user dismissed with a right click. Persisted so the dismissed
  // FT does not come back on the next poll or after a shell restart.
  readonly property string dismissedSetting: String(setting("dismissedResults", ""))
  // The setting lives in shell.json, which any same-user process can edit:
  // bound what is parsed so a corrupted value cannot stall the UI at startup,
  // and keep only well-formed ids (the parser in fetch_scores.py emits ASCII
  // digits only, so anything else could never match a real result anyway).
  // A plain function, not an inline expression, so a handler can parse the
  // NEW value: reading the bound property inside onDismissedSettingChanged
  // yields the previous one.
  function parseDismissedIds(raw) {
    return String(raw === undefined || raw === null ? "" : raw)
      .slice(0, 700).split(",")
      .map(function (s) { return s.trim() })
      .filter(function (s) { return /^[0-9]{1,32}$/.test(s) })
      .slice(-20)
  }
  readonly property var dismissedIds: parseDismissedIds(dismissedSetting)
  // The goal bump. `goalBumpEnabled` is the manifest switch for reduced motion;
  // the shell's own animations switch is honoured too, so a machine that turned
  // animations off with `omarchy toggle animations` does not get a bounce the
  // rest of the shell has stopped drawing. Nothing new is installed or read:
  // Style.reduceMotion is the shell's own flag (Commons/Style.qml), fed by
  // `hyprctl getoption animations:enabled`.
  readonly property bool goalBumpWanted: {
    var v = setting("goalBumpEnabled", true)
    if (typeof v === "string") return v !== "false" && v !== "0" && v !== ""
    return v === true || Number(v) === 1
  }
  readonly property bool goalMotion: root.goalBumpWanted && !Style.reduceMotion

  // --------------------------------------------------------------------- data
  property var liveMatches: []
  // Full live count from the payload: `liveMatches` is capped for rendering,
  // so the "+N" badge and the hero caption would otherwise understate it.
  property int liveTotal: 0
  property var upcoming: []
  property var results: []
  // lastResult is what the UI shows (dismissal applied); rawLastResult is what
  // the board returned, so the filter can be re-applied when the setting
  // changes without waiting for the next poll.
  property var rawLastResult: null
  property var lastResult: null
  property var news: []
  property var teams: []
  property bool loading: true
  property string errorText: ""

  property string tab: "live"
  property var selected: null
  property string summaryFor: ""
  // A summary requested while another one is in flight is queued here: a
  // finished match is fetched only once, so without this it stayed blank.
  property string summaryQueued: ""
  property var summaryStats: []
  property var summaryTimeline: []
  property var summaryLineups: []
  property var summaryCommentary: []
  property bool summaryLoading: false

  // Team search (Teams tab): type to filter in real time.
  property string searchText: ""

  // -------------------------------------------------------------- goal bump
  // One effect on one timeline, carried to every surface that shows the score:
  // the bar number and the panel row for the match whose score changed. Both
  // read `goalScale` and the accent window; neither owns an animation of its
  // own, which matters because the panel rows are Repeater delegates over a
  // fresh array: every payload rebuilds them, so a row that owned its pulse
  // would either start one on every refresh or lose it. Reading the shared
  // timeline, a row rebuilt mid-bump joins the bump already in progress.
  //
  // The bump starts from one place only: startGoalBump(), called by onBoardData
  // when a payload lands. Nothing here is a binding that writes what it reads --
  // `goalScale` is written by the animators below, `goalLit`/`barGoalLit` by
  // startGoalBump() and its timer -- so it cannot re-trigger itself, the shape of
  // the binding loop this plugin already fixed.
  property real goalScale: 1
  property bool goalLit: false
  property bool barGoalLit: false
  // Ids whose score changed in the payload being applied, and the last score
  // line seen per id. Only the ten rows the lists draw are remembered, so the
  // memory is bounded like the rendering; an id with no previous line is a match
  // that started, not a goal.
  property var goalIds: []
  property var seenScores: ({})
  property string seenBarKey: ""
  readonly property int goalBumpInMs: 220
  readonly property int goalBumpSettleMs: 320
  readonly property int goalBumpRestMs: 360
  readonly property int goalBumpMs: root.goalBumpInMs + root.goalBumpSettleMs + root.goalBumpRestMs

  function scorePair(m) {
    if (!m || !m.home || !m.away) return ""
    return String(m.home.score) + ":" + String(m.away.score)
  }

  // What the bar slot shows: the match and its score line.
  function barKeyOf(m) {
    if (!m || !m.id) return ""
    return String(m.id) + "|" + root.scorePair(m)
  }

  // Apply a payload to the bump's memory and report what changed against the
  // previous one. Called once per payload, before the new lists land, so the
  // caller starts the bump after them and the bar and rows already show the new
  // number. An unchanged score in a fresh array reports nothing.
  function noteGoalChange(live) {
    var seen = root.seenScores || ({})
    var next = ({})
    var ids = []
    var limit = Math.min(live ? live.length : 0, 10)
    for (var i = 0; i < limit; i++) {
      var m = live[i]
      if (!m || !m.id) continue
      var id = String(m.id)
      var pair = root.scorePair(m)
      next[id] = pair
      if (seen[id] !== undefined && seen[id] !== pair) ids.push(id)
    }
    root.seenScores = next
    var key = live && live.length > 0 ? root.barKeyOf(live[0]) : ""
    var barChanged = root.seenBarKey !== "" && key !== "" && key !== root.seenBarKey
    root.seenBarKey = key
    return { ids: ids, bar: barChanged }
  }

  function startGoalBump(ids, barChanged) {
    root.goalIds = ids
    root.barGoalLit = barChanged
    root.goalLit = true
    goalBumpTimer.restart()
    // Reduced motion: the accent still marks the change for the same window,
    // the number does not move. The scale is parked at rest so a half-run value
    // from an interrupted bump cannot leak through.
    if (root.goalMotion) goalBump.restart()
    else root.goalScale = 1
  }

  // 1 -> 1.45 -> 0.97 -> 1 in 900 ms, about twice the old 180 + 280 ms. The
  // peak is past the old 1.35 and the settle passes slightly below rest before
  // returning: it leans in and settles instead of twitching. NumberAnimation,
  // not ScaleAnimator: ScaleAnimator animates its target's `scale` and takes no
  // property name, and this timeline lives on root as a plain real so both
  // surfaces can bind to it (a ScaleAnimator writes on the render thread, where
  // a binding would never see the value).
  SequentialAnimation {
    id: goalBump
    NumberAnimation { target: root; property: "goalScale"; from: 1; to: 1.45; duration: root.goalBumpInMs; easing.type: Easing.OutCubic }
    NumberAnimation { target: root; property: "goalScale"; from: 1.45; to: 0.97; duration: root.goalBumpSettleMs; easing.type: Easing.InOutQuad }
    NumberAnimation { target: root; property: "goalScale"; from: 0.97; to: 1; duration: root.goalBumpRestMs; easing.type: Easing.OutQuad }
  }
  // The accent window is the same length as the bump, so colour and motion end
  // together, and it is the whole effect when motion is off.
  Timer {
    id: goalBumpTimer
    interval: root.goalBumpMs
    onTriggered: {
      root.goalLit = false
      root.barGoalLit = false
    }
  }

  // Team selection (draft until you press Save).
  property var pendingFavs: []
  property bool favsDirty: false

  readonly property bool hasLive: (root.liveMatches || []).length > 0
  readonly property bool hasResult: !root.hasLive && root.lastResult !== null
  // Results still worth showing: the dismissed ones disappear from the panel
  // too, not just from the bar.
  // True only when both sides are present and carry the same group label:
  // then one heading is enough. A single side is captioned in its own column
  // instead, so its team is never dropped.
  readonly property bool lineupLabelsShared: {
    var list = root.summaryLineups || []
    if (list.length < 2) return false
    var first = list[0].label || ""
    return list.every(function (l) { return (l.label || "") === first })
  }
  readonly property var visibleResults: (root.results || []).filter(function (m) {
    return m && root.dismissedIds.indexOf(String(m.id)) === -1
  })
  // What the bar shows: the live match, or the result that just finished.
  readonly property var barMatch: root.hasLive ? root.firstLive : (root.hasResult ? root.lastResult : null)
  readonly property var firstLive: root.hasLive ? root.liveMatches[0] : null
  readonly property int extraLive: root.hasLive ? Math.max(0, root.liveTotal - 1) : 0

  readonly property var leagueNames: ({
    "soccer/ita.1": "Serie A", "soccer/eng.1": "Premier League",
    "soccer/esp.1": "LaLiga", "soccer/ger.1": "Bundesliga",
    "soccer/fra.1": "Ligue 1", "soccer/uefa.champions": "Champions",
    "soccer/uefa.europa": "Europa League", "soccer/uefa.euro": "Euros",
    "soccer/uefa.nations": "Nations League", "soccer/ned.1": "Eredivisie",
    "soccer/por.1": "Liga Portugal", "basketball/nba": "NBA",
    "hockey/nhl": "NHL"
  })

  function leagueLabel(league) { return root.leagueNames[league] || league }

  readonly property string heroCaption: {
    if (root.loading) return "LOADING…"
    var n = root.hasLive ? root.liveTotal : 0
    if (n > 0) return n === 1 ? "1 LIVE" : n + " LIVE"
    if (root.hasResult) return "FULL TIME"
    if (root.errorText !== "") return "OFFLINE"
    return "NO LIVE"
  }

  readonly property string tooltipText: {
    if (root.hasLive) {
      var parts = []
      for (var i = 0; i < root.liveMatches.length; i++) {
        var m = root.liveMatches[i]
        parts.push(m.home.abbr + " " + m.home.score + "–" + m.away.score + " " + m.away.abbr + " (" + liveLabel(m) + ")")
      }
      return "Live Scores — " + parts.join(" · ")
    }
    if (root.hasResult) {
      var r = root.lastResult
      return "Live Scores — " + r.home.abbr + " " + r.home.score + "–" + r.away.score + " " + r.away.abbr + " · finished (right-click to dismiss)"
    }
    return "Live Scores — none of your teams are playing"
  }

  function liveLabel(m) {
    if (!m) return ""
    // The backend already knows the sport: "67'", "Q3 5:23", "Final".
    if (m.label) return m.label
    if (m.clock !== "") return m.clock
    return m.detail !== "" ? m.detail : "live"
  }

  // The score is drawn in three pieces (home abbreviation, the score line, the
  // away abbreviation) so the goal bump can scale the digits without moving or
  // resizing the abbreviations. The spaces live inside the outer pieces, so the
  // string, the order and the spacing are exactly the old single Text: a Text's
  // implicitWidth counts a trailing or leading space, and the three widths add
  // up to the one the old text had. The lines are the abbreviations and the
  // score separately; nothing here changes how a score is written.
  function scoreHome(m) {
    if (!m) return ""
    return m.home.abbr + " "
  }

  function scoreDigits(m) {
    if (!m) return "—"
    return m.home.score + "–" + m.away.score
  }

  function scoreAway(m) {
    if (!m) return ""
    return " " + m.away.abbr
  }

  function fmtDate(iso) {
    var d = new Date(iso)
    if (!isFinite(d.getTime())) return ""
    return Qt.formatDateTime(d, "ddd d MMM hh:mm")
  }

  function isFav(id) { return root.pendingFavs.indexOf(id) !== -1 }

  function foldQ(s) {
    var text = String(s || "")
    try { text = text.normalize("NFD").replace(/[̀-ͯ]/g, "") } catch (e) {}
    return text.toLowerCase()
  }

  function teamLabel(id) {
    var found = (root.teams || []).filter(function (t) { return t && String(t.id) === String(id) })[0]
    return found ? found.label : String(id)
  }

  readonly property var searchHits: {
    var q = root.foldQ(root.searchText.trim())
    if (q.length < 2) return []
    var hits = []
    var list = root.teams || []
    for (var i = 0; i < list.length && hits.length < 8; i++) {
      var t = list[i]
      if (!t) continue
      var hay = root.foldQ((t.label || "") + " " + (t.tokens || []).join(" "))
      if (hay.indexOf(q) !== -1) hits.push(t)
    }
    return hits
  }

  function toggleFav(id) {
    var list = root.pendingFavs.slice()
    var i = list.indexOf(id)
    if (i === -1) list.push(id)
    else list.splice(i, 1)
    root.pendingFavs = list
    root.favsDirty = true
  }

  function syncPending() {
    root.pendingFavs = root.favIds.slice()
    root.searchText = ""
    root.favsDirty = false
  }

  function persistSetting(key, value) {
    root.close()
    var entry = { id: root.moduleName }
    // Own keys only: a for-in over a parsed object can pick up inherited
    // keys (a "__proto__" entry in shell.json) and write them back as real
    // settings.
    var source = root.settings || {}
    for (var k in source) {
      if (k === "id") continue
      if (!Object.prototype.hasOwnProperty.call(source, k)) continue
      if (k === "__proto__" || k === "constructor" || k === "prototype") continue
      entry[k] = source[k]
    }
    entry[key] = value
    root.settings = entry
    if (root.bar && root.bar.shell && typeof root.bar.shell.updateEntryInline === "function")
      root.bar.shell.updateEntryInline(root.moduleName, entry)
  }

  // A result the user right-clicked away is not shown again. `ids` defaults
  // to the current setting but can be the value being applied right now.
  function usableResult(result, ids) {
    if (!result || !result.id) return null
    var list = ids === undefined ? root.dismissedIds : ids
    return list.indexOf(String(result.id)) === -1 ? result : null
  }

  // Re-derive what the bar shows from a given dismissed list.
  function applyDismissed(raw) {
    var ids = root.parseDismissedIds(raw)
    root.lastResult = root.usableResult(root.rawLastResult, ids)
    if (!root.lastResult && !root.hasLive) root.selected = null
  }

  function dismissResult() {
    if (!root.hasResult || !root.lastResult) return
    var id = String(root.lastResult.id).trim()
    if (!/^[0-9]{1,32}$/.test(id)) return
    if (root.dismissedIds.indexOf(id) !== -1) return
    var ids = root.dismissedIds.concat([id])
    // Keep the setting small: the last 20 dismissals are enough. Real ESPN
    // ids are 9 digits, so the joined value is ~200 chars; trim further only
    // if unusually long ids would push it past the documented bound.
    if (ids.length > 20) ids = ids.slice(ids.length - 20)
    var joined = ids.join(",")
    while (joined.length > 700 && ids.length > 1) {
      ids = ids.slice(1)
      joined = ids.join(",")
    }
    // Apply before writing: the write is asynchronous through the shell, and
    // the bar must stop showing the result on this click, not 90 s later.
    root.applyDismissed(joined)
    root.persistSetting("dismissedResults", joined)
    root.requestPanelRefresh()
  }

  function saveFavs() {
    root.persistSetting("favoriteTeams", root.pendingFavs.join(","))
    root.favsDirty = false
    Qt.callLater(root.requestPanelRefresh)
  }

  function scriptPath() {
    return decodeURIComponent(Qt.resolvedUrl("fetch_scores.py").toString()).replace(/^file:\/\//, "")
  }

  function refresh() {
    if (boardProc.running) return
    // Rebuild the command every run: the process line
    // freezes startup arguments and would ignore new favorites.
    root.boardPanelEpoch = root.panelEpoch
    boardProc.command = ["python3", root.scriptPath(), "--favorites", root.favSetting, "--leagues", root.leaguesSetting]
    boardProc.running = true
  }

  function runTeams() {
    if (!root.opened) {
      root.teamsDirty = true
      return
    }
    if (teamsProc.running) return
    root.teamsPanelEpoch = root.panelEpoch
    teamsProc.command = ["python3", root.scriptPath(), "--teams", "--leagues", root.leaguesSetting]
    teamsProc.running = true
  }

  // A settings change while closed must not fetch: mark the panel dirty and
  // let onOpenedChanged refresh it. The bar's own 90 s tick is separate.
  function requestPanelRefresh() {
    root.panelDirty = true
    if (root.opened) root.refresh()
  }

  // If leagues or favorites change in settings, reload the panel view right
  // away only while it is open; the bar tick refreshes the bar on its own.
  onLeaguesSettingChanged: {
    root.teamsDirty = true
    root.panelDirty = true
    if (root.opened) {
      root.runTeams()
      root.refresh()
    }
  }
  onFavSettingChanged: {
    root.panelDirty = true
    if (root.opened) root.refresh()
  }
  // Clearing dismissedResults from the settings should bring the result back
  // without waiting for the next poll.
  // Apply the change now: a dismiss must clear the bar at once, and clearing
  // the setting must bring the result back at once. Parsing the new value
  // explicitly avoids reading the still-stale bound property.
  onDismissedSettingChanged: root.applyDismissed(root.dismissedSetting)

  // Logo fetches are driven from these events, never from `visible:`/`source:`
  // bindings. Each one fires exactly when the set of drawn logos can change.
  onBarMatchChanged: root.requestLogos()
  onLiveMatchesChanged: root.requestLogos()
  onVisibleResultsChanged: root.requestLogos()
  onSearchHitsChanged: root.requestLogos()

  onOpenedChanged: {
    root.panelEpoch++
    if (root.opened) {
      if (root.teamsDirty || (root.teams || []).length === 0) root.runTeams()
      if (root.panelDirty) root.refresh()
      if (root.selected) root.refreshSummary()
      // The panel's lists may already be loaded from the bar poll: fetch their
      // logos now that the open gate allows panel requests.
      root.requestLogos()
    } else {
      root.summaryQueued = ""
      root.summaryLoading = false
    }
  }

  function refreshSummary() {
    if (!root.opened) return
    if (!root.selected) return
    if (summaryProc.running) {
      root.summaryQueued = String(root.selected.id)
      return
    }
    root.summaryPanelEpoch = root.panelEpoch
    root.summaryLoading = true
    // Remember which match this summary is for: a late response for a
    // different match must not paint under the current header.
    root.summaryFor = String(root.selected.id)
    summaryProc.command = ["python3", root.scriptPath(), "--summary", root.selected.league, root.selected.id]
    summaryProc.running = true
  }

  function pickMatch(m) {
    root.summaryQueued = ""
    root.selected = m
    root.summaryStats = []
    root.summaryTimeline = []
    root.summaryLineups = []
    root.summaryCommentary = []
    root.refreshSummary()
  }

  function onBoardData(data, panelEpoch) {
    // Bar state: always. The 90 s board poll is the bar's tick and must not
    // depend on the panel being open.
    var live = data.live || []
    // Compare this payload with the previous one BEFORE it lands, and start the
    // bump only after it: the bar and the rows must show the new number when the
    // pulse hits them. A refresh whose scores did not change reports nothing and
    // starts nothing.
    var goal = root.noteGoalChange(live)
    root.liveMatches = live
    root.liveTotal = Number(data.liveTotal !== undefined ? data.liveTotal : live.length) || 0
    root.rawLastResult = data.lastResult || null
    root.lastResult = root.usableResult(root.rawLastResult)
    root.errorText = data.error || ""
    root.loading = false
    if (goal.ids.length > 0 || goal.bar) root.startGoalBump(goal.ids, goal.bar)
    // Panel-only state: only for the open epoch that started this request.
    // A completion that lands after close (or after a close/reopen) changes
    // nothing here; the panel refreshes from a new board result when opened.
    if (!root.opened || panelEpoch !== root.panelEpoch) {
      root.panelDirty = true
      return
    }
    root.upcoming = data.upcoming || []
    root.results = data.results || []
    root.news = data.news || []
    // Keep the match the user picked (live or finished) and refresh its
    // stats; otherwise open on the live match, or on the result that just
    // finished so the panel is never empty when there is something to show.
    var sel = null
    if (root.selected) {
      var want = root.selected.id
      var pool = (root.liveMatches || []).concat(root.results || [])
      sel = pool.filter(function (m) { return m.id === want })[0] || null
    }
    if (!sel) sel = root.firstLive || root.lastResult || null
    var changed = !root.selected || (sel && sel.id !== root.selected.id)
    root.selected = sel
    root.panelDirty = false
    // A live match keeps refreshing its stats every poll; a finished one is
    // fetched once, when it becomes the selection.
    if (sel && root.tab === "live") {
      var isLive = (root.liveMatches || []).some(function (m) { return m.id === sel.id })
      if (changed || isLive) root.refreshSummary()
    }
  }

  // ------------------------------------------------------------ processes
  Process {
    id: boardProc
    stdout: StdioCollector {
      id: boardOut
      waitForEnd: true
      onStreamFinished: {
        // The helper already caps stdout; keep a second bound here so a
        // tampered helper cannot make this string unbounded either.
        var raw = String(text || "").slice(0, root.maxHelperOutputChars)
        if (String(text || "").length > root.maxHelperOutputChars) {
          root.loading = false
          root.errorText = "output-too-large"
          console.warn("live-scores: board output over the cap")
          return
        }
        try {
          root.onBoardData(JSON.parse(raw || "{}"), root.boardPanelEpoch)
        } catch (e) {
          root.loading = false
          root.errorText = "parse-error"
        }
      }
    }
    stderr: StdioCollector {
      id: boardErr
      waitForEnd: true
      onStreamFinished: if ((text || "").trim() !== "") console.warn("live-scores:", text.trim().slice(0, 300))
    }
    onExited: function (code) {
      root.loading = false
      if (code === 0 && root.opened && root.panelDirty) {
        // The result landed while the panel was opening, so its open epoch
        // was stale: fetch once for the now-open panel instead of waiting
        // for the next 90 s bar tick.
        Qt.callLater(root.refresh)
      }
      if (code !== 0 && (root.liveMatches || []).length === 0 && root.errorText === "") {
        root.errorText = "fetch-failed-" + code
        console.warn("live-scores: fetch exited with code", code)
      }
    }
  }

  LogoCache {
    id: logoCache
    helperPath: root.scriptPath()
    panelOpen: root.opened
  }

  Process {
    id: summaryProc
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        root.summaryLoading = false
        // A completion after close (or after a close/reopen) writes nothing.
        if (!root.opened || root.summaryPanelEpoch !== root.panelEpoch) return
        // Stale response: the selection changed while it was in flight.
        if (!root.selected || String(root.selected.id) !== root.summaryFor) return
        if (String(text || "").length > root.maxHelperOutputChars) {
          root.errorText = "output-too-large"
          console.warn("live-scores: summary output over the cap")
          return
        }
        try {
          var data = JSON.parse(String(text || "").slice(0, root.maxHelperOutputChars) || "{}")
          if (data.error) root.errorText = String(data.error).slice(0, 120)
          root.summaryStats = data.stats || []
          root.summaryTimeline = data.timeline || []
          root.summaryLineups = data.lineups || []
          root.summaryCommentary = data.commentary || []
        } catch (e) { console.warn("live-scores: summary parse error") }
      }
    }
    stderr: StdioCollector {
    }
    onExited: {
      root.summaryLoading = false
      // Run the summary that was requested while this one was in flight.
      if (root.summaryQueued !== "") {
        var want = root.summaryQueued
        root.summaryQueued = ""
        if (root.selected && String(root.selected.id) === want) root.refreshSummary()
      }
    }
  }

  Process {
    id: teamsProc
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        // Teams are panel data: after close, or for another open epoch, the
        // completion must not write anything.
        if (!root.opened || root.teamsPanelEpoch !== root.panelEpoch) return
        if (String(text || "").length > root.maxHelperOutputChars) {
          root.teams = []
          console.warn("live-scores: teams output over the cap")
          return
        }
        try {
          root.teams = (JSON.parse(String(text || "").slice(0, root.maxHelperOutputChars) || "{}")).teams || []
          root.teamsDirty = false
          console.log("live-scores: catalogo", root.teams.length, "squadre per", root.leaguesSetting)
        } catch (e) { root.teams = [] }
      }
    }
    stderr: StdioCollector {
      waitForEnd: true
      onStreamFinished: if ((text || "").trim() !== "") console.warn("live-scores teams:", text.trim().slice(0, 500))
    }
  }

  Timer {
    interval: root.refreshIntervalSec * 1000
    running: true
    repeat: true
    triggeredOnStart: true
    onTriggered: root.refresh()
  }

  IpcHandler {
    enabled: !root.manageIpc && root.ipcTarget !== ""
    target: root.ipcTarget
    function open(): void { root.open() }
    function close(): void { root.close() }
    function show(): void { root.open() }
    function hide(): void { root.close() }
    function toggle(): void { root.toggle() }
    function refresh(): string { root.refresh(); return "ok" }
    function setTab(t: string): string {
      var tabs = ["live", "upcoming", "news", "teams"]
      if (tabs.indexOf(t) !== -1) {
        if (t === "teams") root.syncPending()
        root.tab = t
        if (t === "live" && root.selected) root.refreshSummary()
        return "ok"
      }
      return "bad-tab"
    }
    function search(q: string): string {
      root.searchText = q
      return String(root.searchHits.length)
    }
    // Same action as a right click on the bar, so it can be driven without a
    // pointer (and verified headlessly).
    function dismiss(): string {
      if (!root.hasResult) return "no-result"
      root.dismissResult()
      return "ok"
    }
  }

  // ------------------------------------------------------------ bar: live
  Item {
    id: liveItem
    visible: root.hasLive || root.hasResult
    // Every child below is anchored relative to barContent, and barContent is
    // sized by the same explicit chain that sizes this Item, so the hit area
    // always covers what is painted. A centred Row used to report only its
    // spacing as width, leaving a ~19 px MouseArea under a ~130 px widget: a
    // right-click on most of the widget never reached it.
    implicitWidth: barContent.width + Style.space(10)
    implicitHeight: Math.max(Style.font.body * 1.5, Style.space(22))
    width: implicitWidth
    height: implicitHeight

    function triggerPress(button) {
      if (root.bar) root.bar.hideTooltip(liveItem)
      if (button !== Qt.RightButton) { root.toggle(); return }
      // Right click: refresh while a match is live, dismiss a finished result
      // so it stops occupying the bar.
      if (root.hasLive) root.refresh()
      else root.dismissResult()
    }

    Item {
      id: barContent
      anchors.centerIn: parent
      // Widths add up from the known pieces: the state glyph (or dot), the
      // two logos, the score, the status label and the extra-live badge.
      readonly property real stateW: root.hasLive ? Style.space(7) : barCheck.implicitWidth
      readonly property real logoW: root.hasLive || root.hasResult ? Style.font.body * 1.2 : 0
      readonly property real gap: Style.space(5)
      width: stateW + gap + (logoW > 0 ? logoW + gap : 0)
             + barScore.implicitWidth + gap
             + (logoW > 0 ? logoW + gap : 0)
             + barStatus.implicitWidth
             + (barExtra.visible ? gap + barExtra.implicitWidth : 0)
      height: Math.max(Style.font.body * 1.5, Style.space(22))

      // Live: pulsing urgent dot. Finished: a quiet ✓, so a result is never
      // mistaken for a match still being played. The dot and the clock in this
      // row carry that state; the colour only decorates it.
      Text {
        id: barCheck
        visible: !root.hasLive
        anchors.verticalCenter: parent.verticalCenter
        x: 0
        text: "✓"
        textFormat: Text.PlainText
        color: root.barDim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        font.bold: true
      }

      Rectangle {
        visible: root.hasLive
        anchors.verticalCenter: parent.verticalCenter
        x: 0
        width: Style.space(7)
        height: width
        radius: width / 2
        color: root.barUrgent
      }

      Image {
        id: barHomeLogo
        anchors.verticalCenter: parent.verticalCenter
        x: barContent.stateW + barContent.gap
        width: Style.font.body * 1.2
        height: width
        visible: root.cachedLogoSource(root.barMatch ? root.barMatch.home.logo : "", true) !== ""
        source: root.cachedLogoSource(root.barMatch ? root.barMatch.home.logo : "", true)
        fillMode: Image.PreserveAspectFit
        mipmap: true
        cache: true
      }

      // Three pieces, one row: the bump scales barScoreDigits only, so the
      // abbreviations keep their size and the status label does not move. The
      // spaces are inside the outer pieces, which is what keeps the resting
      // layout identical to the old single Text (and keeps this Row's
      // implicitWidth the same value barContent and the neighbours chain from).
      Row {
        id: barScore
        // While the bump is lit the whole score takes the derived accent; the
        // rest of the time it keeps the colour the state already gives it. One
        // property, three pieces: the ternaries are not repeated per Text.
        readonly property color scoreColour: root.barGoalLit ? root.barGoalAccent
          : (root.hasLive ? root.barForeground : root.barDim)
        anchors.verticalCenter: parent.verticalCenter
        x: barContent.stateW + barContent.gap
           + (barHomeLogo.visible ? barContent.logoW + barContent.gap : 0)
        spacing: 0

        Text {
          id: barScoreHome
          text: root.scoreHome(root.barMatch)
          textFormat: Text.PlainText
          color: barScore.scoreColour
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          font.bold: true
        }

        Text {
          id: barScoreDigits
          text: root.barMatch ? root.scoreDigits(root.barMatch) : ""
          textFormat: Text.PlainText
          color: barScore.scoreColour
          // Scale, not layout: implicitWidth is untouched, so the abbreviations,
          // the logos and the status label stay where they are.
          scale: root.goalMotion && root.barGoalLit ? root.goalScale : 1
          transformOrigin: Item.Center
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          font.bold: true
        }

        Text {
          id: barScoreAway
          text: root.scoreAway(root.barMatch)
          textFormat: Text.PlainText
          color: barScore.scoreColour
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          font.bold: true
        }
      }

      Image {
        id: barAwayLogo
        anchors.verticalCenter: parent.verticalCenter
        x: barScore.x + barScore.implicitWidth + barContent.gap
        width: Style.font.body * 1.2
        height: width
        visible: root.cachedLogoSource(root.barMatch ? root.barMatch.away.logo : "", true) !== ""
        source: root.cachedLogoSource(root.barMatch ? root.barMatch.away.logo : "", true)
        fillMode: Image.PreserveAspectFit
        mipmap: true
        cache: true
      }

      Text {
        id: barStatus
        anchors.verticalCenter: parent.verticalCenter
        x: barScore.x + barScore.implicitWidth + barContent.gap
           + (barAwayLogo.visible ? barContent.logoW + barContent.gap : 0)
        text: root.barMatch ? root.liveLabel(root.barMatch) : ""
        textFormat: Text.PlainText
        color: root.hasLive ? root.barUrgent : root.barDim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        font.bold: true
      }

      Text {
        id: barExtra
        anchors.verticalCenter: parent.verticalCenter
        x: barStatus.x + barStatus.implicitWidth + barContent.gap
        visible: root.extraLive > 0
        text: "+" + root.extraLive
        textFormat: Text.PlainText
        color: root.barDim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
      }
    }

    MouseArea {
      anchors.fill: parent
      acceptedButtons: Qt.LeftButton | Qt.RightButton
      hoverEnabled: true
      onClicked: function (mouse) { liveItem.triggerPress(mouse.button) }
      onContainsMouseChanged: {
        if (!root.bar) return
        if (containsMouse) root.bar.showTooltip(liveItem, root.tooltipText)
        else root.bar.hideTooltip(liveItem)
      }
      Component.onCompleted: if (root.bar && root.bar.registerClickTarget) root.bar.registerClickTarget(liveItem)
      Component.onDestruction: if (root.bar && root.bar.unregisterClickTarget) root.bar.unregisterClickTarget(liveItem)
    }

  }

  // ------------------------------------------------------- bar: no live
  BarIconButton {
    id: idleButton
    // Only when there is neither a live match NOR a finished one: this
    // button is declared after liveItem and would paint over the result.
    visible: !root.hasLive && !root.hasResult
    anchors.fill: parent
    bar: root.bar
    text: ""
    tooltipText: root.errorText !== "" ? "Live Scores — offline, retrying on its own" : "Live Scores — no live match"
    active: false
    onPressed: function (buttonCode) {
      if (buttonCode === Qt.RightButton) root.refresh()
      else {
        root.tab = "live"
        root.toggle()
      }
    }
  }

  // ------------------------------------------------------- panel anchor
  Item {
    id: panelAnchor
    anchors.right: parent.right
    width: 1
    height: parent.height
  }

  // -------------------------------------------------------------- panel
  KeyboardPanel {
    id: panel
    anchorItem: panelAnchor
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: keyCatcher
    contentWidth: Style.space(380)
    contentHeight: panel.fittedContentHeight(column.implicitHeight, Style.space(600))

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      onActivateRequested: root.refresh()
      onCloseRequested: root.close()
      onTextKey: function (t) {
        if (t === "r" || t === "R") root.refresh()
        else if (t === "1") root.tab = "live"
        else if (t === "2") root.tab = "upcoming"
        else if (t === "3") root.tab = "news"
        else if (t === "4") { root.tab = "teams"; root.syncPending() }
      }

      Flickable {
        id: panelFlick
        anchors.fill: parent
        contentWidth: width
        contentHeight: column.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        interactive: contentHeight > height
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

        Column {
          id: column
          width: panelFlick.width
          spacing: Style.space(12)

          // Hero.
          Item {
            width: parent.width
            implicitHeight: Math.max(heroIcon.implicitHeight, heroLabels.implicitHeight)

            Text {
              id: heroIcon
              text: root.hasLive ? "\uf1e3" : "\uf1e3"
              textFormat: Text.PlainText
              color: root.hasLive ? root.urgent : root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.display
              anchors.left: parent.left
              anchors.verticalCenter: parent.verticalCenter
            }

            Column {
              id: heroLabels
              anchors.left: heroIcon.right
              anchors.leftMargin: Style.space(14)
              anchors.right: parent.right
              spacing: Style.space(2)

              Text {
                width: parent.width
                text: "Live Scores"
                textFormat: Text.PlainText
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.title
                font.bold: true
                elide: Text.ElideRight
              }

              Text {
                width: parent.width
                text: root.heroCaption
                textFormat: Text.PlainText
                color: Qt.darker(root.foreground, 1.4)
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
                font.letterSpacing: 1.2
                elide: Text.ElideRight
              }
            }
          }

          // Tab.
          Row {
            width: parent.width
            spacing: Style.space(6)

            Button {
              text: "Live"
              selected: root.tab === "live"
              leftAlign: false
              onClicked: root.tab = "live"
            }
            Button {
              text: "Upcoming"
              selected: root.tab === "upcoming"
              onClicked: root.tab = "upcoming"
            }
            Button {
              text: "News"
              selected: root.tab === "news"
              onClicked: root.tab = "news"
            }
            Button {
              text: "Teams"
              selected: root.tab === "teams"
              onClicked: { root.tab = "teams"; root.syncPending() }
            }
          }

          // ------------------------------------------------- Live tab
          Column {
            width: parent.width
            spacing: Style.space(10)
            visible: root.tab === "live"

            Text {
              width: parent.width
              visible: root.loading
              text: "Loading scores…"
              textFormat: Text.PlainText
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
            }

            Text {
              width: parent.width
              visible: !root.loading && !root.hasLive && !root.hasResult && root.errorText === ""
              text: "No live match right now. Your teams’ upcoming games are below — open Teams to change them."
              textFormat: Text.PlainText
              wrapMode: Text.WordWrap
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
            }

            Text {
              width: parent.width
              visible: !root.loading && root.errorText !== ""
              text: "Can’t reach the data (offline?). Retrying on its own — press R to retry now."
              textFormat: Text.PlainText
              wrapMode: Text.WordWrap
              color: root.urgent
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
            }

            Repeater {
              model: root.hasLive ? root.liveMatches.slice(0, 10) : []

              Column {
                id: matchBlock
                required property var modelData
                required property int index
                width: parent.width
                spacing: Style.space(8)

                // Clickable row: select the match and load its stats.
                Rectangle {
                  width: parent.width
                  implicitHeight: headRow.implicitHeight + Style.space(14)
                  radius: Style.space(8)
                  color: root.selected && root.selected.id === matchBlock.modelData.id
                    ? Qt.rgba(root.accent.r, root.accent.g, root.accent.b, 0.14) : "transparent"
                  border.color: root.selected && root.selected.id === matchBlock.modelData.id
                    ? root.accent : "transparent"

                  Row {
                    id: headRow
                    anchors.centerIn: parent
                    spacing: Style.space(8)

                    Image {
                      anchors.verticalCenter: parent.verticalCenter
                      width: Style.font.title * 1.4
                      height: width
                      visible: root.cachedLogoSource(matchBlock.modelData.home.logo) !== ""
                      source: root.cachedLogoSource(matchBlock.modelData.home.logo)
                      fillMode: Image.PreserveAspectFit
                      mipmap: true
                      cache: true
                    }
                    // Three pieces, one row: the bump scales the digits only,
                    // exactly as in the bar. The spaces are inside the outer
                    // pieces, so the three widths add up to the one the old
                    // single Text had and the Row stays where it was.
                    Row {
                      id: rowScore
                      // The row's own backdrop: the card, plus the selection
                      // tint this row paints over it.
                      readonly property bool selectedRow: !!root.selected && root.selected.id === matchBlock.modelData.id
                      // Lit while the bump window is open and THIS match's score
                      // is one of the ones that changed. A refresh with the same
                      // scores leaves goalIds as it was and never opens the
                      // window, so the row stays at rest.
                      readonly property bool goalRow: root.goalLit
                        && root.goalIds.indexOf(String(matchBlock.modelData.id)) !== -1
                      // The lit colour, derived once per row against the surface
                      // the digits really sit on, and read by all three pieces.
                      readonly property color scoreColour: goalRow
                        ? ActiveMark.derive(root.accent, root.foreground,
                                            root.rowSurface(selectedRow))
                        : root.foreground
                      anchors.verticalCenter: parent.verticalCenter
                      spacing: 0

                      Text {
                        id: rowScoreHome
                        text: root.scoreHome(matchBlock.modelData)
                        textFormat: Text.PlainText
                        color: rowScore.scoreColour
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.title
                        font.bold: true
                      }

                      Text {
                        id: rowScoreDigits
                        text: root.scoreDigits(matchBlock.modelData)
                        textFormat: Text.PlainText
                        color: rowScore.scoreColour
                        scale: root.goalMotion && rowScore.goalRow ? root.goalScale : 1
                        transformOrigin: Item.Center
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.title
                        font.bold: true
                      }

                      Text {
                        id: rowScoreAway
                        text: root.scoreAway(matchBlock.modelData)
                        textFormat: Text.PlainText
                        color: rowScore.scoreColour
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.title
                        font.bold: true
                      }
                    }
                    Image {
                      anchors.verticalCenter: parent.verticalCenter
                      width: Style.font.title * 1.4
                      height: width
                      visible: root.cachedLogoSource(matchBlock.modelData.away.logo) !== ""
                      source: root.cachedLogoSource(matchBlock.modelData.away.logo)
                      fillMode: Image.PreserveAspectFit
                      mipmap: true
                      cache: true
                    }
                    Text {
                      anchors.verticalCenter: parent.verticalCenter
                      text: root.liveLabel(matchBlock.modelData)
                      textFormat: Text.PlainText
                      color: matchBlock.modelData.finished ? root.dim : root.urgent
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.body
                      font.bold: true
                    }
                  }

                  MouseArea {
                    anchors.fill: parent
                    acceptedButtons: Qt.LeftButton
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: root.pickMatch(matchBlock.modelData)
                  }
                }

                Text {
                  width: parent.width
                  horizontalAlignment: Text.AlignHCenter
                  text: matchBlock.modelData.leagueName + " · " + matchBlock.modelData.home.name + " – " + matchBlock.modelData.away.name
                  textFormat: Text.PlainText
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  elide: Text.ElideRight
                }
              }
            }

            // Finished matches: when nothing is live, the match that just
            // ended stays here for the rest of the day, marked "Full time".
            Column {
              width: parent.width
              spacing: Style.space(8)
              visible: !root.hasLive && (root.visibleResults || []).length > 0

              Text {
                width: parent.width
                text: "Full time"
                textFormat: Text.PlainText
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.body
                font.bold: true
              }

              Repeater {
                model: (root.visibleResults || []).slice(0, 3)

                Column {
                  id: resultBlock
                  required property var modelData
                  width: parent.width
                  spacing: Style.space(2)

                  Rectangle {
                    width: parent.width
                    implicitHeight: resultRow.implicitHeight + Style.space(10)
                    radius: Style.space(8)
                    color: root.selected && root.selected.id === resultBlock.modelData.id
                      ? Qt.rgba(root.accent.r, root.accent.g, root.accent.b, 0.14) : "transparent"
                    border.color: root.selected && root.selected.id === resultBlock.modelData.id
                      ? root.accent : "transparent"

                    Row {
                      id: resultRow
                      anchors.centerIn: parent
                      spacing: Style.space(6)

                      Image {
                        anchors.verticalCenter: parent.verticalCenter
                        width: Style.font.body * 1.2
                        height: width
                        visible: root.cachedLogoSource(resultBlock.modelData.home.logo) !== ""
                        source: root.cachedLogoSource(resultBlock.modelData.home.logo)
                        fillMode: Image.PreserveAspectFit
                        mipmap: true
                        cache: true
                      }
                      Text {
                        anchors.verticalCenter: parent.verticalCenter
                        text: resultBlock.modelData.home.abbr + " " + resultBlock.modelData.home.score + "–" + resultBlock.modelData.away.score + " " + resultBlock.modelData.away.abbr
                        textFormat: Text.PlainText
                        color: root.foreground
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.title
                        font.bold: true
                      }
                      Image {
                        anchors.verticalCenter: parent.verticalCenter
                        width: Style.font.body * 1.2
                        height: width
                        visible: root.cachedLogoSource(resultBlock.modelData.away.logo) !== ""
                        source: root.cachedLogoSource(resultBlock.modelData.away.logo)
                        fillMode: Image.PreserveAspectFit
                        mipmap: true
                        cache: true
                      }
                      Text {
                        anchors.verticalCenter: parent.verticalCenter
                        // A clear "finished" marker, not the urgency colour.
                        text: "✓ " + root.liveLabel(resultBlock.modelData)
                        textFormat: Text.PlainText
                        color: root.dim
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.caption
                        font.bold: true
                      }
                    }

                    MouseArea {
                      anchors.fill: parent
                      acceptedButtons: Qt.LeftButton
                      hoverEnabled: true
                      cursorShape: Qt.PointingHandCursor
                      onClicked: root.pickMatch(resultBlock.modelData)
                    }
                  }

                  Text {
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    text: resultBlock.modelData.leagueName + " · " + resultBlock.modelData.home.name + " – " + resultBlock.modelData.away.name
                    textFormat: Text.PlainText
                    color: root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    elide: Text.ElideRight
                  }
                }
              }
            }

            // Selected match. The links are always reachable; only the data
            // rows below are gated on the summary having content.
            Column {
              width: parent.width
              spacing: Style.space(6)
              visible: root.selected !== null

              Text {
                width: parent.width
                visible: root.summaryLoading || (root.summaryStats || []).length > 0
                text: "Stats"
                textFormat: Text.PlainText
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.body
                font.bold: true
              }

              Text {
                width: parent.width
                visible: root.summaryLoading
                text: "Loading stats…"
                textFormat: Text.PlainText
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.body
              }

              Repeater {
                model: root.summaryLoading ? [] : (root.summaryStats || []).slice(0, 20)

                StatRow {
                  required property var modelData
                  label: modelData.label
                  homeValue: String(modelData.home)
                  awayValue: String(modelData.away)
                  homeAbbr: root.selected ? root.selected.home.abbr : ""
                  awayAbbr: root.selected ? root.selected.away.abbr : ""
                }
              }

              // Goal, card and scoring-play timeline.
              Repeater {
                model: root.summaryLoading ? [] : (root.summaryTimeline || []).slice(0, 15)

                Text {
                  required property var modelData
                  width: parent.width
                  text: (modelData.kind === "goal" || modelData.kind === "penalty" || modelData.kind === "score" ? "⚽ " : modelData.kind === "card" ? "🟨 " : "· ")
                        + ((modelData.kind === "score" && modelData.clock !== "") ? modelData.clock + " · " : "")
                        + modelData.text
                        + (modelData.team !== "" ? " (" + modelData.team + ")" : "")
                        + ((modelData.score || "") !== "" ? "  " + modelData.score : "")
                  textFormat: Text.PlainText
                  wrapMode: Text.WordWrap
                  color: modelData.kind === "goal" || modelData.kind === "penalty" || modelData.kind === "score" ? root.foreground : root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.body
                }
              }

              Row {
                width: parent.width
                spacing: Style.space(8)

                Button {
                  text: "Open on FlashScore"
                  onClicked: Qt.openUrlExternally("https://www.flashscore.it/")
                }
                Button {
                  visible: root.selected && (root.selected.espnLink || "").indexOf("https://") === 0
                  text: "Gamecast ESPN"
                  onClicked: Qt.openUrlExternally(root.selected ? root.selected.espnLink : "")
                }
              }

              // Lineups (when available).
              Column {
                width: parent.width
                spacing: Style.space(6)
                visible: !root.summaryLoading && (root.summaryLineups || []).length > 0

                Text {
                  width: parent.width
                  // The backend knows what the group is ("Lineups",
                  // "Starters", "Forwards"). Only a heading shared by both
                  // sides goes here: a mixed payload (Forwards vs Defenses)
                  // is labelled per column further down instead. An empty
                  // text still lays out a line, so hide it instead.
                  visible: text !== ""
                  text: root.lineupLabelsShared && root.summaryLineups
                        && root.summaryLineups.length > 0
                        ? (root.summaryLineups[0].label || "Lineups") : ""
                  textFormat: Text.PlainText
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.body
                  font.bold: true
                }

                Row {
                  width: parent.width
                  spacing: Style.space(10)

                  Repeater {
                    model: (root.summaryLineups || []).slice(0, 2)

                    Column {
                      required property var modelData
                      width: (parent.width - Style.space(10)) / 2
                      spacing: Style.space(2)
                      Text {
                        width: parent.width
                        // Column heading, shown only when the two sides are
                        // different groups (the shared case is titled once
                        // above). It comes from the payload, so it is a
                        // fixed literal on the backend side.
                        // The team is always captioned unless the payload
                        // gave none (an entry without an abbreviation would
                        // otherwise reserve a blank line); the group is added
                        // only when the two sides differ, since a shared one
                        // is already the heading above.
                        visible: text !== ""
                        text: modelData.team
                              + (((modelData.label || "") !== "" && !root.lineupLabelsShared)
                                 ? " · " + modelData.label : "")
                        textFormat: Text.PlainText
                        color: root.accent
                        font.family: root.fontFamily
                        font.pixelSize: Style.font.caption
                        font.bold: true
                        elide: Text.ElideRight
                      }

                      Repeater {
                        model: modelData.players

                        Text {
                          required property var modelData
                          width: parent.width
                          text: (modelData.num !== "" ? modelData.num + " " : "") + modelData.name + (modelData.pos !== "" ? " (" + modelData.pos + ")" : "") + ((modelData.stat || "") !== "" ? " · " + modelData.stat : "")
                          textFormat: Text.PlainText
                          color: root.dim
                          font.family: root.fontFamily
                          font.pixelSize: Style.font.caption
                          elide: Text.ElideRight
                        }
                      }
                    }
                  }
                }
              }

              // Text commentary (play-by-play, ESPN English).
              Column {
                width: parent.width
                spacing: Style.space(4)
                visible: !root.summaryLoading && (root.summaryCommentary || []).length > 0

                Text {
                  width: parent.width
                  text: "Commentary"
                  textFormat: Text.PlainText
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.body
                  font.bold: true
                }

                Repeater {
                  model: (root.summaryCommentary || []).slice(0, 15)

                  Text {
                    required property var modelData
                    width: parent.width
                    text: (modelData.clock !== "" ? modelData.clock + " — " : "") + modelData.text
                    textFormat: Text.PlainText
                    wrapMode: Text.WordWrap
                    color: root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                  }
                }
              }
            }

            // When there is no live match: upcoming preview.
            Column {
              width: parent.width
              spacing: Style.space(4)
              visible: !root.hasLive && (root.upcoming || []).length > 0

              Text {
                width: parent.width
                text: "Upcoming matches"
                textFormat: Text.PlainText
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.body
                font.bold: true
              }

              Repeater {
                model: root.upcoming.slice(0, 4)

                Text {
                  required property var modelData
                  width: parent.width
                  text: modelData.home.abbr + " – " + modelData.away.abbr + "  ·  " + root.fmtDate(modelData.date)
                  textFormat: Text.PlainText
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.body
                  elide: Text.ElideRight
                }
              }
            }
          }

          // --------------------------------------------- Upcoming tab
          Column {
            width: parent.width
            spacing: Style.space(6)
            visible: root.tab === "upcoming"

            Text {
              width: parent.width
              text: "Upcoming matches"
              textFormat: Text.PlainText
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
              font.bold: true
            }

            Text {
              width: parent.width
              visible: (root.upcoming || []).length === 0
              text: root.loading ? "Loading…" : "No upcoming matches for your teams."
              textFormat: Text.PlainText
              wrapMode: Text.WordWrap
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
            }

            Repeater {
              model: root.upcoming.slice(0, 10)

              Column {
                required property var modelData
                width: parent.width
                spacing: Style.space(2)

                Text {
                  width: parent.width
                  text: modelData.home.abbr + " – " + modelData.away.abbr
                  textFormat: Text.PlainText
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.body
                  elide: Text.ElideRight
                }
                Text {
                  width: parent.width
                  text: root.fmtDate(modelData.date) + "  ·  " + root.leagueLabel(modelData.league)
                  textFormat: Text.PlainText
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                }
              }
            }

            // Past results (favorites only).
            Text {
              width: parent.width
              visible: (root.visibleResults || []).length > 0
              text: "Results"
              textFormat: Text.PlainText
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
              font.bold: true
            }

            Repeater {
              model: root.visibleResults.slice(0, 10)

              Text {
                required property var modelData
                width: parent.width
                text: modelData.home.abbr + " " + modelData.home.score + "–" + modelData.away.score + " " + modelData.away.abbr + "  ·  " + (modelData.detail !== "" ? modelData.detail + "  ·  " : "") + root.leagueLabel(modelData.league)
                textFormat: Text.PlainText
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.body
                elide: Text.ElideRight
              }
            }
          }

          // ------------------------------------------------ News tab
          Column {
            width: parent.width
            spacing: Style.space(8)
            visible: root.tab === "news"

            Text {
              width: parent.width
              visible: (root.news || []).length === 0
              text: root.loading ? "Loading…" : "No news right now."
              textFormat: Text.PlainText
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
            }

            Repeater {
              model: root.news.slice(0, 10)

              Column {
                required property var modelData
                width: parent.width
                spacing: Style.space(2)

                Text {
                  width: parent.width
                  text: modelData.headline
                  textFormat: Text.PlainText
                  wrapMode: Text.WordWrap
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.body
                  font.bold: true
                }
                Text {
                  width: parent.width
                  visible: (modelData.description || "") !== ""
                  text: modelData.description
                  textFormat: Text.PlainText
                  wrapMode: Text.WordWrap
                  maximumLineCount: 2
                  elide: Text.ElideRight
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                }
                Text {
                  width: parent.width
                  visible: (modelData.link || "") !== ""
                  text: (modelData.league || "") !== "" ? modelData.league + " · open ↗" : "open ↗"
                  textFormat: Text.PlainText
                  color: root.accent
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption

                  MouseArea {
                    anchors.fill: parent
                    acceptedButtons: Qt.LeftButton
                    cursorShape: Qt.PointingHandCursor
                    onClicked: if ((modelData.link || "").indexOf("https://") === 0) Qt.openUrlExternally(modelData.link)
                  }
                }
              }
            }
          }

          // ------------------------------------------------ Teams tab
          Column {
            width: parent.width
            spacing: Style.space(8)
            visible: root.tab === "teams"

            Text {
              width: parent.width
              text: "Your teams (" + root.pendingFavs.length + ")"
              textFormat: Text.PlainText
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
              font.bold: true
            }

            Flow {
              width: parent.width
              spacing: Style.space(6)

              Repeater {
                model: root.pendingFavs

                Button {
                  required property var modelData
                  text: "✕ " + root.teamLabel(modelData)
                  selected: true
                  onClicked: root.toggleFav(modelData)
                }
              }
            }

            Text {
              width: parent.width
              visible: root.pendingFavs.length === 0
              text: "No teams yet: search for one below."
              textFormat: Text.PlainText
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
            }

            Text {
              width: parent.width
              text: "Add more: type to search Serie A, Premier, Liga, Bundesliga, Ligue 1, Eredivisie, cups, national teams, NBA and NHL."
              textFormat: Text.PlainText
              wrapMode: Text.WordWrap
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
              font.bold: true
            }

            TextField {
              id: teamSearch
              width: parent.width
              placeholderText: "Search teams… (e.g. real, lakers, inter)"
              maximumLength: 120
              text: root.searchText
              onTextChanged: root.searchText = text
              onAccepted: {
                if (root.searchHits.length > 0) {
                  root.toggleFav(String(root.searchHits[0].id))
                  root.searchText = ""
                }
              }
            }

            Text {
              width: parent.width
              visible: root.searchText.trim().length >= 2 && root.searchHits.length === 0
              text: "No team found: try another name or enable more leagues in settings."
              textFormat: Text.PlainText
              wrapMode: Text.WordWrap
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
            }

            Repeater {
              model: root.searchHits

              Row {
                required property var modelData
                width: parent.width
                spacing: Style.space(8)

                Image {
                  anchors.verticalCenter: parent.verticalCenter
                  width: Style.font.title * 1.2
                  height: width
                  visible: root.cachedLogoSource(modelData.logo) !== ""
                  source: root.cachedLogoSource(modelData.logo)
                  fillMode: Image.PreserveAspectFit
                  mipmap: true
                  cache: true
                }

                Text {
                  anchors.verticalCenter: parent.verticalCenter
                  visible: (modelData.logo || "") === ""
                  text: ""
                  textFormat: Text.PlainText
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.body
                }

                Column {
                  width: parent.width - Style.space(110)
                  anchors.verticalCenter: parent.verticalCenter
                  spacing: Style.space(1)

                  Text {
                    width: parent.width
                    text: modelData.label
                    textFormat: Text.PlainText
                    color: root.foreground
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.body
                    elide: Text.ElideRight
                  }
                  Text {
                    width: parent.width
                    text: root.leagueLabel(modelData.league)
                    textFormat: Text.PlainText
                    color: root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                  }
                }

                Button {
                  anchors.verticalCenter: parent.verticalCenter
                  text: root.isFav(String(modelData.id)) ? "✓" : "＋"
                  selected: root.isFav(String(modelData.id))
                  onClicked: root.toggleFav(String(modelData.id))
                }
              }
            }

            Button {
              text: root.favsDirty ? "Save favorites" : "Saved ✓"
              selected: root.favsDirty
              onClicked: if (root.favsDirty) root.saveFavs()
            }
          }
        }
      }
    }
  }

  // FlashScore-style stat row: home value, dual bar, away value.
  component StatRow: Item {
    id: statRow
    property string label: ""
    property string homeValue: ""
    property string awayValue: ""
    property string homeAbbr: ""
    property string awayAbbr: ""
    width: parent ? parent.width : 0
    implicitHeight: statCol.implicitHeight + Style.space(4)

    function num(v) {
      var n = parseFloat(String(v).replace(",", "."))
      return isFinite(n) ? n : NaN
    }

    readonly property real h: statRow.num(statRow.homeValue)
    readonly property real a: statRow.num(statRow.awayValue)
    readonly property real ratio: {
      if (!isFinite(statRow.h) && !isFinite(statRow.a)) return 0.5
      var hh = isFinite(statRow.h) ? statRow.h : 0
      var aa = isFinite(statRow.a) ? statRow.a : 0
      if (hh + aa <= 0) return 0.5
      return hh / (hh + aa)
    }

    Column {
      id: statCol
      width: parent.width
      spacing: Style.space(3)

      Text {
        width: parent.width
        horizontalAlignment: Text.AlignHCenter
        text: statRow.label
        textFormat: Text.PlainText
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
      }

      Row {
        width: parent.width
        spacing: Style.space(6)

        Text {
          width: Style.space(44)
          horizontalAlignment: Text.AlignRight
          anchors.verticalCenter: parent.verticalCenter
          text: statRow.homeValue
          textFormat: Text.PlainText
          color: root.foreground
          font.family: root.fontFamily
          font.pixelSize: Style.font.body
          font.bold: true
        }

        Item {
          width: parent.width - Style.space(44) * 2 - Style.space(12)
          height: Style.space(6)
          anchors.verticalCenter: parent.verticalCenter

          Rectangle {
            anchors.fill: parent
            radius: height / 2
            color: Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.15)
          }
          Rectangle {
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            height: parent.height
            width: Math.round(parent.width * statRow.ratio)
            radius: height / 2
            color: root.accent
          }
        }

        Text {
          width: Style.space(44)
          anchors.verticalCenter: parent.verticalCenter
          text: statRow.awayValue
          textFormat: Text.PlainText
          color: root.foreground
          font.family: root.fontFamily
          font.pixelSize: Style.font.body
          font.bold: true
        }
      }
    }
  }

  Component.onCompleted: {
    root.syncPending()
    root.runTeams()
  }
}
