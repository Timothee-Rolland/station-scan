/* Écran « Ajuster le cadrage » : quart de tour, redressement fin et cadre à 4 coins.
   Le dessin reproduit exactement le calcul du Pi (imaging.tourner / appliquer) :
   rotation totale = quarts × 90° dans le sens des aiguilles − angle, cadre agrandi pour tout contenir,
   puis rectangle gardé en fractions de l'image tournée. */
window.Cadrage = (function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var zone = $("cad-zone"), canvas = $("cad-canvas"), cadre = $("cad-cadre");
  var img = new Image();
  var etat = null;          // { quarts, angle, boite: [x0, y0, x1, y1] }
  var dispW = 0, dispH = 0; // taille affichée de l'image tournée
  var rappelOk = null, rappelAnnuler = null;
  var MIN = 0.03;

  function tailleTournee() {
    var t = (etat.quarts * 90 - etat.angle) * Math.PI / 180;
    var w = img.naturalWidth, h = img.naturalHeight, c = Math.abs(Math.cos(t)), s = Math.abs(Math.sin(t));
    return { w: w * c + h * s, h: w * s + h * c, t: t };
  }

  function dessiner() {
    if (!img.naturalWidth) return;
    var r = tailleTournee();
    var maxW = zone.parentNode.clientWidth;
    var maxH = Math.max(260, window.innerHeight * (window.innerWidth >= 760 ? 0.58 : 0.5));
    var k = Math.min(maxW / r.w, maxH / r.h);
    dispW = Math.round(r.w * k); dispH = Math.round(r.h * k);
    zone.style.width = dispW + "px"; zone.style.height = dispH + "px";
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(dispW * dpr); canvas.height = Math.round(dispH * dpr);
    var ctx = canvas.getContext("2d");
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.fillStyle = "#e8e6e1"; ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.translate(canvas.width / 2, canvas.height / 2);
    ctx.rotate(r.t);
    var e = k * dpr;
    ctx.drawImage(img, -img.naturalWidth * e / 2, -img.naturalHeight * e / 2, img.naturalWidth * e, img.naturalHeight * e);
    placerCadre();
  }

  function placerCadre() {
    var b = etat.boite;
    cadre.style.left = (b[0] * dispW) + "px"; cadre.style.top = (b[1] * dispH) + "px";
    cadre.style.width = ((b[2] - b[0]) * dispW) + "px"; cadre.style.height = ((b[3] - b[1]) * dispH) + "px";
    // à l'écran : positif = vers la droite (sens des aiguilles), l'inverse de la convention du Pi
    var u = -etat.angle;
    $("cad-angle").value = u;
    $("cad-angle-val").textContent = (u > 0 ? "+" : "") + u.toFixed(1).replace(".", ",") + "°";
  }

  // --- glisser les coins ou le cadre entier ---
  var prise = null;
  function debut(e) {
    e.preventDefault(); e.stopPropagation();
    var coin = e.target.getAttribute && e.target.getAttribute("data-coin");
    prise = { coin: coin || "tout", x: e.clientX, y: e.clientY, b: etat.boite.slice(), id: e.pointerId };
    (e.target.setPointerCapture ? e.target : cadre).setPointerCapture(e.pointerId);
  }
  function bouger(e) {
    if (!prise || e.pointerId !== prise.id) return;
    var dx = (e.clientX - prise.x) / dispW, dy = (e.clientY - prise.y) / dispH, b = prise.b.slice();
    if (prise.coin === "tout") {
      var w = b[2] - b[0], h = b[3] - b[1];
      b[0] = Math.min(1 - w, Math.max(0, b[0] + dx)); b[1] = Math.min(1 - h, Math.max(0, b[1] + dy));
      b[2] = b[0] + w; b[3] = b[1] + h;
    } else {
      if (prise.coin.charAt(1) === "g") b[0] = Math.min(b[2] - MIN, Math.max(0, b[0] + dx));
      else b[2] = Math.max(b[0] + MIN, Math.min(1, b[2] + dx));
      if (prise.coin.charAt(0) === "h") b[1] = Math.min(b[3] - MIN, Math.max(0, b[1] + dy));
      else b[3] = Math.max(b[1] + MIN, Math.min(1, b[3] + dy));
    }
    etat.boite = b; placerCadre();
  }
  function fin() { prise = null; }
  cadre.addEventListener("pointerdown", debut);
  Array.prototype.forEach.call(cadre.querySelectorAll(".poignee"), function (p) {
    p.addEventListener("pointerdown", debut);
    p.addEventListener("pointermove", bouger);
    p.addEventListener("pointerup", fin); p.addEventListener("pointercancel", fin);
  });
  cadre.addEventListener("pointermove", bouger);
  cadre.addEventListener("pointerup", fin); cadre.addEventListener("pointercancel", fin);

  // --- outils ---
  function tournerQuart() {
    // le cadre suit l'image : (x, y) → (1 - y, x) pour un quart de tour horaire
    var b = etat.boite;
    etat.boite = [1 - b[3], b[0], 1 - b[1], b[2]];
    etat.quarts = (etat.quarts + 1) % 4;
    dessiner();
  }
  function changerAngle(v) {
    etat.angle = Math.round(Math.max(-20, Math.min(20, v)) * 10) / 10;
    dessiner();
  }
  $("cad-quart").onclick = tournerQuart;
  $("cad-angle").oninput = function () { changerAngle(-parseFloat(this.value)); };
  $("cad-moins").onclick = function () { changerAngle(etat.angle + 0.2); };   // un peu vers la gauche
  $("cad-plus").onclick = function () { changerAngle(etat.angle - 0.2); };    // un peu vers la droite
  $("cad-ok").onclick = function () { rappelOk(etat, false); };
  $("cad-auto").onclick = function () { rappelOk(null, true); };
  $("cad-annuler").onclick = function () { rappelAnnuler(); };
  window.addEventListener("resize", function () { if (!$("ecran-cadrage").hidden) dessiner(); });

  function ouvrir(partie, ok, annuler) {
    etat = JSON.parse(JSON.stringify(partie.cadrage || { quarts: 0, angle: 0, boite: [0, 0, 1, 1] }));
    rappelOk = ok; rappelAnnuler = annuler;
    img.onload = dessiner;
    img.src = partie.entier;
    if (img.complete && img.naturalWidth) dessiner();
  }
  return { ouvrir: ouvrir, redessiner: dessiner };
})();
