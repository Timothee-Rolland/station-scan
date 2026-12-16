/* Visionneuse plein écran : pincer / double-toucher (iPhone, iPad), molette / double-clic (Mac).
   Quand on zoome, la zone visible est redemandée au Pi en pleine définition. */
window.Visionneuse = (function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var racine = $("visionneuse"), img = $("vis-image"), hd = $("vis-hd");
  var partieId = null, natW = 0, natH = 0;   // taille de l'aperçu affiché
  var s = 1, tx = 0, ty = 0, sMin = 1;        // échelle et décalage (en px écran)
  var pointeurs = {}, depart = null, dernierTap = 0, minuteurHD = null, demande = 0;

  function appliquer() {
    var W = racine.clientWidth, H = racine.clientHeight, w = natW * s, h = natH * s;
    // garder l'image dans l'écran
    tx = w <= W ? (W - w) / 2 : Math.min(0, Math.max(W - w, tx));
    ty = h <= H ? (H - h) / 2 : Math.min(0, Math.max(H - h, ty));
    var t = "translate(" + tx + "px," + ty + "px) scale(" + s + ")";
    img.style.transform = t; img.style.webkitTransform = t;
    hd.hidden = true;
    clearTimeout(minuteurHD); minuteurHD = setTimeout(chargerHD, 250);
    $("vis-aide").textContent = s > sMin * 1.05 ? "Zoom ×" + (s / sMin).toFixed(1).replace(".", ",") : "Pincez ou touchez deux fois pour zoomer";
  }

  function chargerHD() {
    if (!partieId || s <= sMin * 1.15) { $("vis-charge").hidden = true; return; }
    var W = racine.clientWidth, H = racine.clientHeight;
    var x0 = Math.max(0, -tx / s), y0 = Math.max(0, -ty / s);
    var x1 = Math.min(natW, (W - tx) / s), y1 = Math.min(natH, (H - ty) / s);
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    var largeur = Math.round((x1 - x0) * s * dpr);
    var n = ++demande;
    var url = "/api/parties/" + partieId + "/zone?x0=" + (x0 / natW).toFixed(5) + "&y0=" + (y0 / natH).toFixed(5) +
              "&x1=" + (x1 / natW).toFixed(5) + "&y1=" + (y1 / natH).toFixed(5) + "&largeur=" + largeur;
    $("vis-charge").hidden = false;
    var im = new Image();
    im.onload = function () {
      if (n !== demande) return;
      hd.src = im.src;
      hd.style.width = ((x1 - x0) * s) + "px"; hd.style.height = ((y1 - y0) * s) + "px";
      var t = "translate(" + (tx + x0 * s) + "px," + (ty + y0 * s) + "px)";
      hd.style.transform = t; hd.style.webkitTransform = t;
      hd.hidden = false; $("vis-charge").hidden = true;
    };
    im.onerror = function () { if (n === demande) $("vis-charge").hidden = true; };
    im.src = url;
  }

  function zoomer(facteur, cx, cy) {
    var ns = Math.max(sMin, Math.min(sMin * 12, s * facteur));
    tx = cx - (cx - tx) * (ns / s); ty = cy - (cy - ty) * (ns / s); s = ns;
    appliquer();
  }

  function ouvrir(apercu, id) {
    partieId = id || null;
    if (racine.hidden && !(history.state && history.state.visionneuse)) history.pushState({ visionneuse: true }, "", location.href);
    racine.hidden = false; hd.hidden = true; $("vis-charge").hidden = true;
    document.body.style.overflow = "hidden";
    img.onload = function () {
      natW = img.naturalWidth; natH = img.naturalHeight;
      img.style.width = natW + "px"; img.style.height = natH + "px";
      sMin = Math.min(racine.clientWidth / natW, (racine.clientHeight - 70) / natH);
      s = sMin; tx = 0; ty = 0; appliquer();
    };
    img.src = apercu;
  }
  // « précédent » du navigateur (ou balayage sur iPhone) ferme la visionneuse sans changer d'écran
  var retourInterne = false;
  function cacher() { racine.hidden = true; demande++; document.body.style.overflow = ""; }
  function fermer() {
    if (racine.hidden) return;
    cacher();
    if (history.state && history.state.visionneuse) { retourInterne = true; history.back(); }
  }
  window.addEventListener("popstate", function (e) {   // enregistré avant celui de l'appli
    if (retourInterne) { retourInterne = false; e.stopImmediatePropagation(); return; }
    if (!racine.hidden) { cacher(); e.stopImmediatePropagation(); }
  });
  $("vis-fermer").onclick = fermer;
  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && !racine.hidden) fermer(); });

  // --- gestes (Pointer Events : iOS 13+, Safari Mac) ---
  var scene = $("vis-scene");
  function centre() {
    var p = Object.keys(pointeurs).map(function (k) { return pointeurs[k]; });
    if (!p.length) return { x: 0, y: 0, d: 0 };
    if (p.length === 1) return { x: p[0].x, y: p[0].y, d: 0 };
    return { x: (p[0].x + p[1].x) / 2, y: (p[0].y + p[1].y) / 2, d: Math.hypot(p[0].x - p[1].x, p[0].y - p[1].y) };
  }
  scene.addEventListener("pointerdown", function (e) {
    scene.setPointerCapture && scene.setPointerCapture(e.pointerId);
    pointeurs[e.pointerId] = { x: e.clientX, y: e.clientY };
    depart = { c: centre(), s: s, tx: tx, ty: ty };
    if (Object.keys(pointeurs).length === 1) {
      var maintenant = Date.now();
      if (maintenant - dernierTap < 300) {  // double toucher / double clic
        if (s > sMin * 1.05) { s = sMin; appliquer(); } else zoomer(3, e.clientX, e.clientY);
        dernierTap = 0;
      } else dernierTap = maintenant;
    }
  });
  scene.addEventListener("pointermove", function (e) {
    if (!pointeurs[e.pointerId]) return;
    pointeurs[e.pointerId] = { x: e.clientX, y: e.clientY };
    var c = centre();
    if (c.d && depart.c.d) {
      var ns = Math.max(sMin, Math.min(sMin * 12, depart.s * c.d / depart.c.d));
      tx = c.x - (depart.c.x - depart.tx) * (ns / depart.s);
      ty = c.y - (depart.c.y - depart.ty) * (ns / depart.s);
      s = ns;
    } else {
      tx = depart.tx + (c.x - depart.c.x); ty = depart.ty + (c.y - depart.c.y);
    }
    appliquer();
  });
  function relacher(e) {
    delete pointeurs[e.pointerId];
    depart = { c: centre(), s: s, tx: tx, ty: ty };
  }
  scene.addEventListener("pointerup", relacher);
  scene.addEventListener("pointercancel", relacher);
  scene.addEventListener("wheel", function (e) {
    e.preventDefault();
    zoomer(Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.002)), e.clientX, e.clientY);
  }, { passive: false });
  // Safari iOS : empêcher le zoom de la page entière pendant la visionneuse
  ["gesturestart", "gesturechange"].forEach(function (t) {
    racine.addEventListener(t, function (e) { e.preventDefault(); });
  });
  window.addEventListener("resize", function () { if (!racine.hidden && natW) { sMin = Math.min(racine.clientWidth / natW, (racine.clientHeight - 70) / natH); s = Math.max(s, sMin); appliquer(); } });

  return { ouvrir: ouvrir };
})();
