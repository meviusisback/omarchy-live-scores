.pragma library
.import "ActiveMark.js" as ActiveMark

// The finished end of the bar slot's live/finished change.
//
// This plugin's own file, kept out of ActiveMark.js on purpose: that file is a
// byte-identical copy of the shared reference (ente-auth 062144b, md5
// c4c6d559d66530b883e433e0fd40d825) so a reviewer can check it with one command.
// Only the maths this plugin adds lives here, and it reuses the reference's
// mix, contrastRatio and CONTRAST_FLOOR rather than restating them.
//
// The ink is walked toward the surface and the furthest step that still holds
// the floor wins, so the finished mark is the quietest one that reads. Walking
// toward the surface is what "dimmer" means on either kind of bar -- darker ink
// on a light one, lighter ink on a dark one. A plain darkening was the other way
// about on a light bar: it made the finished mark louder than the ink.
var DIM_STEPS = 20

function dimMark(ink, surface) {
  if (!ink) return ink
  if (!surface || surface.a < 1) return Qt.darker(ink, 1.5)
  for (var step = DIM_STEPS; step >= 0; step--) {
    var candidate = ActiveMark.mix(ink, surface, step / DIM_STEPS)
    if (ActiveMark.contrastRatio(candidate, surface) >= ActiveMark.CONTRAST_FLOOR) return candidate
  }
  return ink
}
