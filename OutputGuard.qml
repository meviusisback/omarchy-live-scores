import QtQuick

// Polls a StdioCollector's live byte count and trips once per run when the
// stream crosses the cap. It only works with `waitForEnd: false`: with the
// default collector the text/data stay frozen until the stream ends, so a
// polling guard would only ever see the previous run and could never stop a
// runaway helper. The collector exposes `data` as a QByteArray/ArrayBuffer
// whose byteLength updates live.
Item {
  id: guard
  property var collector: null
  property int cap: 1048576
  // Recorded at spawn: a collector keeps the previous run's data until the new
  // run writes its first byte, and that stale value must not trip the guard.
  property int startBytes: 0
  property bool armed: false
  signal tripped(int bytes)

  readonly property int bytes: {
    if (!guard.collector) return 0
    var data = guard.collector.data
    return data && data.byteLength !== undefined ? Number(data.byteLength) : 0
  }

  function begin() {
    guard.startBytes = guard.bytes
    guard.armed = true
  }

  function reset() {
    guard.armed = false
    guard.startBytes = 0
  }

  Timer {
    interval: 100
    repeat: true
    running: guard.armed
    onTriggered: {
      if (!guard.armed) return
      if (guard.bytes !== guard.startBytes && guard.bytes > guard.cap) {
        guard.armed = false
        guard.tripped(guard.bytes)
      }
    }
  }
}
