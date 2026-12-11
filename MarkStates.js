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

// The surface behind a selected panel row.
//
// The row paints `alpha` of the accent over the opaque card, so the surface is
// the linear mix of the two. The mix is exact in floating point, but the screen
// is 8-bit and the compositor rounds the blend down: on Catppuccin Latte the
// float mix #d2def5 lands on screen as #d1ddf4, one level lower on every
// channel. A colour derived against the ideal mix can therefore sit just under
// the floor on the surface that is really painted -- the row accent stopped one
// step early at #305dbd (4.49:1) for exactly that reason.
//
// One 8-bit level below the float mix is never brighter than what the
// compositor can paint, so a colour that clears the floor against it clears the
// floor on screen. If the card itself is translucent there is no nameable
// surface at all and the card is returned unchanged, which ActiveMark.derive()
// handles by falling back to the ink.
function byteFloorDown(value) {
  var clamped = Math.max(0, Math.min(1, value))
  var byte = Math.floor(clamped * 255)
  return Math.max(0, byte - 1) / 255
}

function rowSurface(card, accent, alpha) {
  if (!card || !accent) return card
  if (card.a < 1) return card
  var mixed = ActiveMark.mix(card, accent, alpha)
  return Qt.rgba(byteFloorDown(mixed.r), byteFloorDown(mixed.g),
                 byteFloorDown(mixed.b), 1)
}
