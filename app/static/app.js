/* Station de scan — interface. JavaScript simple, sans dépendance ni compilation,
   pour tourner sur iPhone, iPad (même ancien) et Mac. */
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var MOIS = ["janvier","février","mars","avril","mai","juin","juillet","août","septembre","octobre","novembre","décembre"];

  var ref = { techniques: [], series: [], formats: [], pilotage: true };
  var fiche = nouvelleFiche();
  var oeuvre = null;      // œuvre en cours côté serveur
  var minuteur = null;
  var historique = [];

  function nouvelleFiche(base) {
    base = base || {};
    return { titre: "", serie_id: base.serie_id || null, format: base.format || null,
             annee: base.annee || null, mois: base.mois || null, vers: !!base.vers,
             techniques: (base.techniques || []).slice(), lieu: base.lieu || "" };
  }

  // ---------- réseau ----------
  function api(methode, url, corps) {
    var opts = { method: methode, headers: {} };
    if (corps !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(corps); }
    return fetch(url, opts).then(function (r) {
      $("hors-ligne").hidden = true;
      if (!r.ok) return r.json().catch(function () { return {}; }).then(function (e) {
        throw new Error(typeof e.detail === "string" ? e.detail : "Erreur " + r.status);
      });
      return r.json();
    }, function (err) {
      $("hors-ligne").hidden = false;   // Pi qui redémarre, Wi-Fi coupé…
      throw err;
    });
  }

  // ---------- navigation ----------
  var correction = null;   // œuvre enregistrée dont on corrige la fiche
  var versoDe = null;      // œuvre enregistrée dont on va scanner le verso
  var TITRES = { dossiers: "Dossiers", catalogue: "Toutes les œuvres", oeuvre: "Œuvre", accueil: "Atelier", fiche: "Nouvelle œuvre", scan: "Scanner", verif: "Vérifier le scan", cadrage: "Ajuster le cadrage", fin: "C'est enregistré" };
  // ---------- adresses : chaque écran consultable a la sienne (recharger, « précédent », lien gardé) ----------
  var remplacerAdresse = false;   // vrai quand on rejoue l'adresse du navigateur : ne pas l'empiler
  function adresse(chemin) {
    var r = remplacerAdresse; remplacerAdresse = false;
    if (location.pathname === chemin) return;
    history[r ? "replaceState" : "pushState"](null, "", chemin);
  }
  function adresseDossier(chemin) {
    return "/dossiers" + (chemin ? "/" + chemin.split("/").map(encodeURIComponent).join("/") : "");
  }
  var generation = 0;   // change à chaque changement d'écran (appli ou navigateur) : réponses tardives ignorées
  function route() {
    generation++; clearTimeout(minuteur);   // un scan suivi en fond ne doit pas ramener de force à son écran
    remplacerAdresse = true;
    var p = location.pathname.replace(/\/+$/, "");
    if (p === "/oeuvres") { afficher("catalogue"); chercher(); return; }
    if (p.indexOf("/oeuvres/") === 0) {
      var id = parseInt(p.slice(9), 10);
      if (isNaN(id)) { afficher("catalogue"); chercher(); return; }
      api("GET", "/api/catalogue/" + id).then(function (o) { montrerOeuvre(o); })
        .catch(function (e) { remplacerAdresse = true; afficher("catalogue"); chercher(); alerte(e); });
      return;
    }
    if (p === "/dossiers" || p.indexOf("/dossiers/") === 0) {
      var ch = "";
      try { ch = p.slice(10).split("/").map(function (m) { return decodeURIComponent(m); }).join("/"); } catch (e) { /* adresse abîmée : racine */ }
      ouvrirDossier(ch);
      return;
    }
    afficher("accueil");   // accueil, et les écrans de saisie ou de scan (on y revient par « Reprendre »)
  }
  window.addEventListener("popstate", route);

  // Réponse tardive d'un écran qu'on a quitté (retour, « précédent », autre œuvre) : ignorée.
  function ici(fn) { var g = generation; return function (x) { if (g === generation) return fn(x); }; }

  var silencieux = false;   // mise à jour en place de l'écran ouvert (voir « à jour tout seul »)
  function afficher(nom, sansHistorique) {
    if (silencieux && !$("ecran-" + nom).hidden) return;
    if ($("ecran-" + nom).hidden) { generation++; clearTimeout(minuteur); }   // on change vraiment d'écran
    ["accueil","catalogue","dossiers","oeuvre","fiche","scan","verif","cadrage","fin"].forEach(function (n) { $("ecran-" + n).hidden = n !== nom; });
    $("titre-ecran").textContent = nom === "fiche" && correction ? "Modifier l'œuvre" : TITRES[nom];
    if (!sansHistorique) historique.push(nom);
    $("btn-retour").style.visibility = ["fiche", "scan", "catalogue", "dossiers", "oeuvre"].indexOf(nom) >= 0 ? "visible" : "hidden";
    window.scrollTo(0, 0);
    if (nom === "accueil") { historique = ["accueil"]; chargerAccueil(); }
    if (nom === "accueil") adresse("/");
    else if (nom === "catalogue") adresse("/oeuvres");
    else if (["fiche", "scan", "verif", "cadrage", "fin"].indexOf(nom) >= 0 && !correction) adresse("/nouvelle");
  }
  $("btn-retour").onclick = function () {
    var actuel = historique[historique.length - 1];
    if (actuel === "scan") { afficher("fiche"); return; }
    if (actuel === "fiche" && correction) { historique.pop(); afficher(historique.pop() || "accueil"); return; }
    if (actuel === "oeuvre" && historique[historique.length - 2] === "catalogue") { historique.pop(); historique.pop(); afficher("catalogue"); return; }
    if (actuel === "oeuvre" && historique[historique.length - 2] === "dossiers") { historique.pop(); historique.pop(); ouvrirDossier(dossierCourant); return; }
    if (actuel === "dossiers" && dossierCourant) {   // remonter d'un niveau
      historique.pop(); ouvrirDossier(dossierCourant.split("/").slice(0, -1).join("/")); return;
    }
    afficher("accueil");
  };

  // ---------- accueil ----------
  function vignette(o) {
    var d = document.createElement("div"); d.className = "item";
    d.innerHTML = '<img loading="lazy" alt="">' + "<p><b></b><br><span class='discret'></span></p>";
    d.querySelector("img").src = o.vignette;
    d.querySelector("b").textContent = o.code + (o.site_publiee ? " · en ligne" : o.site_id ? " · sur le site" : "");
    d.querySelector("span").textContent = o.titre || o.serie || "Sans titre";
    d.onclick = function () { montrerOeuvre(o); };
    return d;
  }
  var oeuvreAffichee = null;
  function montrerOeuvre(o) {
    oeuvreAffichee = o;
    afficher("oeuvre");
    adresse("/oeuvres/" + o.id + "-" + encodeURIComponent(o.code));
    $("oeuvre-image").src = o.image;
    $("oeuvre-image").onclick = function () { Visionneuse.ouvrir(o.image, null); };
    $("oeuvre-code").textContent = o.code;
    var date = o.annee ? ((o.vers ? "vers " : "") + (o.mois ? MOIS[o.mois - 1] + " " : "") + o.annee) : "—";
    var lignes = [["Titre", o.titre || "Sans titre"], ["Série", o.serie || "—"],
                  ["Techniques", (o.techniques_noms || []).join(", ") || "—"], ["Date de réalisation", date],
                  ["Lieu", o.lieu || "—"],
                  ["Dimensions", o.largeur_cm ? (o.largeur_cm.toFixed(1) + " × " + o.hauteur_cm.toFixed(1) + " cm").replace(/\./g, ",") : "—"],
                  ["Enregistrée le", (o.validee_le || "").slice(0, 10).split("-").reverse().join("/")]];
    var dl = $("oeuvre-fiche"); dl.innerHTML = "";
    lignes.forEach(function (l) {
      var dt = document.createElement("dt"), dd = document.createElement("dd");
      dt.textContent = l[0]; dd.textContent = l[1]; dl.appendChild(dt); dl.appendChild(dd);
    });
    dessinerVerso(o);
    $("btn-corriger").onclick = function () {
      correction = o; sansVerso(); fiche = nouvelleFiche(o); fiche.titre = o.titre || "";
      $("mode-serie").hidden = true; dessinerFiche(); afficher("fiche");
    };
    // envoyée sur le site (fiche CRH créée, publiée ou non) : sa fiche se modifie là-bas, et revient ici toute seule
    var surSite = !!(o.site_id || o.site_publiee);
    $("oeuvre-site").hidden = !surSite;
    $("oeuvre-site").textContent = (o.site_publiee ? "Publiée sur le site" : "Envoyée sur le site, pas encore publiée") +
      (o.site_id ? " (" + o.site_id + ")" : "") + " : son nom et sa fiche se modifient dans l'atelier du site.";
    $("btn-corriger").hidden = surSite;
    $("btn-voir-dossier").hidden = !o.dossier;
    $("btn-voir-dossier").onclick = function () { ouvrirDossier(o.dossier); };
    $("btn-corbeille").onclick = function () {
      confirmer("Mettre « " + (o.titre || o.code) + (o.verso_de ? " » (verso)" : " »") + " à la corbeille ? Elle disparaît du catalogue et des dossiers. " +
                (o.verso ? "Son verso part avec elle. " : "") +
                "Ses fichiers restent récupérables sur le Pi, et son code ne sera jamais redonné.", function () {
        api("POST", "/api/oeuvres/" + o.id + "/corbeille").then(function () { afficher("catalogue"); chercher(); }).catch(alerte);
      });
    };
    // leporello : refaire l'assemblage avec le calcul actuel, depuis les scans d'origine
    var r = $("btn-refusion");
    r.hidden = !(o.nb_parties > 1);
    r.disabled = false; r.textContent = "↻ Refaire la fusion";
    r.onclick = function () {
      confirmer("Refaire la fusion des " + o.nb_parties + " scans ? Cela prend plusieurs minutes. " +
                "La nouvelle remplace l'ancienne, avec la même fiche ; les scans d'origine ne bougent pas." +
                (surSite ? " Le site reprendra la nouvelle image tout seul (dans les 10 minutes après la fin)." : ""), function () {
        r.disabled = true; r.textContent = "Fusion…";
        var g = generation;
        function suivre(x) {
          if (g !== generation) return;            // on a quitté l'œuvre : la fusion continue sur le Pi
          var e = x.enregistrement;
          if (e && e.etat === "erreur") { r.disabled = false; r.textContent = "↻ Refaire la fusion"; alerte(new Error(e.message)); return; }
          if (!e) {
            r.textContent = "✓ Fusion refaite";
            $("oeuvre-image").src = o.image + (o.image.indexOf("?") >= 0 ? "&" : "?") + "r=" + Date.now();
            return;
          }
          var m = Math.floor(e.duree / 60), sec = ("0" + (e.duree % 60)).slice(-2);
          r.textContent = (e.etape || "Fusion") + "… " + m + ":" + sec;
          setTimeout(function () {
            api("GET", "/api/oeuvres/" + o.id).then(suivre, function () { suivre(x); });
          }, 3000);
        }
        api("POST", "/api/oeuvres/" + o.id + "/refaire-fusion").then(suivre).catch(function (err) {
          r.disabled = false; r.textContent = "↻ Refaire la fusion"; alerte(err);
        });
      });
    };
  }
  // ---------- recto-verso ----------
  // Œuvre peinte des deux côtés (un leporello) : le verso se scanne comme une œuvre, rangé avec le recto.
  function dateTexte(o) { return o.annee ? ((o.vers ? "vers " : "") + (o.mois ? MOIS[o.mois - 1] + " " : "") + o.annee) : ""; }
  function sansVerso() { versoDe = null; $("mode-verso").hidden = true; }
  function dessinerVerso(o) {
    var b = $("oeuvre-verso"); b.innerHTML = "";
    function bouton(texte, clic) { var x = document.createElement("button"); x.className = "btn"; x.textContent = texte; x.onclick = clic; b.appendChild(x); }
    function texte(t) { var p = document.createElement("p"); p.className = "discret"; p.textContent = t; b.appendChild(p); }
    if (o.verso_de) {
      texte("C'est le verso de « " + ((o.recto && (o.recto.titre || o.recto.code)) || "son recto") + " ».");
      bouton("↺ Voir le recto", function () { api("GET", "/api/catalogue/" + o.verso_de).then(montrerOeuvre).catch(alerte); });
      return;
    }
    var v = o.verso;
    if (v && v.etat === "validee") {
      if (v.vignette) {
        var img = document.createElement("img"); img.src = v.vignette; img.alt = "Verso"; img.className = "vignette-verso";
        img.onclick = function () { Visionneuse.ouvrir(v.image, null); }; b.appendChild(img);
      }
      texte("Verso" + (dateTexte(v) ? " · " + dateTexte(v) : "") + (v.code ? " (" + v.code + ")" : ""));
      bouton("↻ Voir le verso", function () { api("GET", "/api/catalogue/" + v.id).then(montrerOeuvre).catch(alerte); });
    } else if (v) {
      texte("Le verso est en cours de scan.");
      bouton("Reprendre le verso", function () { api("GET", "/api/oeuvres/" + v.id).then(ici(ouvrirOeuvre)).catch(alerte); });
    } else {
      bouton("Scanner le verso", function () {
        correction = null; oeuvre = null; versoDe = o;
        fiche = nouvelleFiche(o); fiche.titre = o.titre || "";
        $("mode-serie").hidden = true;
        $("mode-verso").textContent = "Verso de « " + (o.titre || o.code) + " » : vérifiez la date de réalisation du verso";
        $("mode-verso").hidden = false;
        dessinerFiche(); afficher("fiche");
      });
    }
  }

  // ---------- dossiers des archives ----------
  var dossierCourant = "";
  function taille(o) {
    if (o < 1024 * 1024) return Math.max(1, Math.round(o / 1024)) + " Ko";
    if (o < 1024 * 1024 * 1024) return (o / 1048576).toFixed(o < 10485760 ? 1 : 0).replace(".", ",") + " Mo";
    return (o / 1073741824).toFixed(1).replace(".", ",") + " Go";
  }
  function ouvrirDossier(chemin) {
    api("GET", "/api/dossiers?chemin=" + encodeURIComponent(chemin || "")).then(function (r) {
      dossierCourant = r.chemin;
      if (historique[historique.length - 1] !== "dossiers") afficher("dossiers"); else if (!silencieux) window.scrollTo(0, 0);
      adresse(adresseDossier(r.chemin));
      // dossier d'une œuvre : sa version web (légère) en tête
      var fig = $("dossier-image"), img = fig.querySelector("img");
      fig.hidden = !(r.oeuvre && r.oeuvre.image);
      if (!fig.hidden) {
        img.src = r.oeuvre.image;
        img.onclick = function () { Visionneuse.ouvrir(r.oeuvre.image, null); };
      } else img.removeAttribute("src");
      var fil = $("fil-dossiers"); fil.innerHTML = "";
      r.parents.forEach(function (p, i) {
        if (i) { var s = document.createElement("span"); s.textContent = "›"; fil.appendChild(s); }
        var b = document.createElement("button"); b.textContent = p.nom;
        b.onclick = function () { ouvrirDossier(p.chemin); }; fil.appendChild(b);
      });
      var bf = $("btn-dossier-fiche");
      bf.hidden = !r.oeuvre;
      bf.onclick = function () {
        api("GET", "/api/catalogue/" + r.oeuvre.id).then(function (o) { montrerOeuvre(o); }).catch(alerte);
      };
      var g = $("liste-dossiers"); g.innerHTML = "";
      r.dossiers.forEach(function (d) {
        var e = document.createElement("div"); e.className = "item dossier";
        e.innerHTML = (d.vignette ? '<img loading="lazy" alt="">' : '<div class="icone">📁</div>') + "<p><b></b><br><span class='discret'></span></p>";
        if (d.vignette) e.querySelector("img").src = d.vignette;
        e.querySelector("b").textContent = d.nom;
        e.querySelector("span").textContent = d.elements + " élément" + (d.elements > 1 ? "s" : "");
        e.onclick = function () { ouvrirDossier(d.chemin); };
        g.appendChild(e);
      });
      var ul = $("liste-fichiers"); ul.innerHTML = "";
      r.fichiers.forEach(function (f) {
        var li = document.createElement("li");
        li.innerHTML = (f.vignette ? '<img loading="lazy" alt="">' : '<span class="icone"></span>') +
          '<a target="_blank" rel="noopener"></a>';
        if (!f.vignette && f.image && r.oeuvre && r.oeuvre.vignette && f.chemin.split("/").length === r.chemin.split("/").length + 1) {
          f.vignette = r.oeuvre.vignette; f.apercu = r.oeuvre.image;   // le PNG pleine définition : vignette de l'œuvre
          li.innerHTML = '<img loading="lazy" alt=""><a target="_blank" rel="noopener"></a>';
        }
        if (f.vignette) li.querySelector("img").src = f.vignette;
        else li.querySelector(".icone").textContent = f.image ? "🖼" : "📄";
        var a = li.querySelector("a"); a.href = f.url; a.textContent = f.nom;
        if (f.telecharger) { a.removeAttribute("target"); a.setAttribute("download", f.nom); }   // gros fichiers : jamais dans un onglet
        var sm = document.createElement("small"); sm.textContent = taille(f.taille); a.appendChild(sm);
        if (f.vignette && f.image) {
          li.querySelector("img").onclick = function () { Visionneuse.ouvrir(f.apercu || (f.nom.slice(-5) === ".webp" ? f.url : f.vignette), null); };
        }
        ul.appendChild(li);
      });
      $("dossier-vide").hidden = r.dossiers.length + r.fichiers.length > 0;
    }).catch(function (e) {
      // dossier renommé ou déplacé depuis : on remonte au parent
      if (chemin) { remplacerAdresse = true; ouvrirDossier(chemin.split("/").slice(0, -1).join("/")); }
      alerte(e);
    });
  }
  $("btn-dossiers").onclick = function () { ouvrirDossier(""); };

  var minuteurRecherche = null;
  function chercher() {
    var q = $("champ-recherche").value;
    api("GET", "/api/catalogue?limite=300&q=" + encodeURIComponent(q)).then(function (liste) {
      var c = $("catalogue-complet"); c.innerHTML = "";
      liste.forEach(function (o) { c.appendChild(vignette(o)); });
      $("recherche-compte").textContent = liste.length ? liste.length + " œuvre" + (liste.length > 1 ? "s" : "") : "Aucune œuvre trouvée";
    }).catch(function () {});
  }
  $("champ-recherche").oninput = function () { clearTimeout(minuteurRecherche); minuteurRecherche = setTimeout(chercher, 250); };
  $("btn-tout-voir").onclick = function () { afficher("catalogue"); chercher(); };

  function chargerAccueil() {
    correction = null;
    api("GET", "/api/en-cours").then(function (o) {
      $("reprise").hidden = !o;
      if (o) { oeuvre = o; $("reprise-resume").textContent = resumeTexte(o); }
    }).catch(function () {});
    api("GET", "/api/catalogue").then(function (liste) {
      var c = $("catalogue"); c.innerHTML = "";
      $("catalogue-vide").hidden = liste.length > 0;
      liste.slice(0, 12).forEach(function (o) { c.appendChild(vignette(o)); });
    }).catch(function () {});
  }
  $("btn-nouvelle").onclick = function () { correction = null; oeuvre = null; sansVerso(); $("mode-serie").hidden = true; fiche = nouvelleFiche(); dessinerFiche(); afficher("fiche"); };
  $("btn-reprendre").onclick = function () {
    // relire l'œuvre : un scan ou un envoi a pu finir depuis l'arrivée sur l'accueil
    var g = generation;
    api("GET", "/api/en-cours").then(function (o) {
      if (g !== generation) return;
      if (!o) { chargerAccueil(); return; }
      fiche = nouvelleFiche(o); fiche.titre = o.titre || "";
      var e = o.enregistrement;
      if (e && e.etat === "en_cours") { dessinerVerif(o); $("btn-valider").disabled = false; $("btn-valider").click(); return; }   // reprend l'avancement, ne relance rien
      ouvrirOeuvre(o);
    }).catch(alerte);
  };

  // ---------- fiche ----------
  function puce(texte, actif, clic, aide) {
    var b = document.createElement("button");
    b.type = "button"; b.className = "puce"; b.setAttribute("aria-pressed", actif ? "true" : "false");
    b.textContent = texte;
    if (aide) { var s = document.createElement("small"); s.textContent = aide; b.appendChild(s); }
    b.onclick = clic; return b;
  }
  function dessinerFiche() {
    var s = $("choix-series"); s.innerHTML = "";
    s.appendChild(puce("Aucune", !fiche.serie_id, function () { fiche.serie_id = null; dessinerFiche(); }));
    ref.series.forEach(function (x) {
      s.appendChild(puce(x.nom, fiche.serie_id === x.id, function () { choisirSerie(x); }));
    });
    var t = $("choix-techniques"); t.innerHTML = "";
    ref.techniques.forEach(function (x) {
      var on = fiche.techniques.indexOf(x.id) >= 0;
      t.appendChild(puce(x.nom, on, function () {
        if (on) fiche.techniques.splice(fiche.techniques.indexOf(x.id), 1); else fiche.techniques.push(x.id);
        dessinerFiche();
      }));
    });
    var f = $("choix-formats"); f.innerHTML = "";
    ref.formats.forEach(function (x) {
      f.appendChild(puce(x.nom, fiche.format === x.id, function () { fiche.format = x.id; dessinerFiche(); }, x.aide));
    });
    $("champ-titre").value = fiche.titre || "";
    $("champ-lieu").value = fiche.lieu || "";
    var dl = $("liste-lieux"); dl.innerHTML = "";
    (ref.lieux || []).forEach(function (n) { var o = document.createElement("option"); o.value = n; dl.appendChild(o); });
    $("champ-annee").value = fiche.annee || "";
    $("champ-mois").value = fiche.mois || "";
    $("btn-vers").setAttribute("aria-pressed", fiche.vers ? "true" : "false");
    $("bloc-format").hidden = !!correction;
    $("btn-pret").disabled = !correction && !fiche.format;
    $("btn-pret").textContent = correction ? "Enregistrer les modifications" : (fiche.format ? "Prête à scanner" : "Choisissez un format");
  }
  function choisirSerie(s) {
    fiche.serie_id = s.id;
    if (correction) { dessinerFiche(); return; }   // changer de série ne complète ni la date ni la technique
    if (!fiche.techniques.length && s.techniques.length) fiche.techniques = s.techniques.slice();
    if (!fiche.format && s.format) fiche.format = s.format;
    if (!fiche.annee && s.annee) fiche.annee = s.annee;
    dessinerFiche();
  }
  $("champ-titre").oninput = function () { fiche.titre = this.value; };
  $("champ-lieu").oninput = function () { fiche.lieu = this.value; };
  function retenirLieu() {   // un lieu nouveau rejoint la liste proposée
    var l = (fiche.lieu || "").trim();
    if (l && ref.lieux && !ref.lieux.some(function (x) { return x.toLowerCase() === l.toLowerCase(); })) ref.lieux.push(l);
  }
  $("champ-annee").oninput = function () { var v = parseInt(this.value, 10); fiche.annee = v >= 1940 && v <= 2100 ? v : null; };
  $("champ-mois").onchange = function () { fiche.mois = this.value ? parseInt(this.value, 10) : null; };
  $("btn-vers").onclick = function () { fiche.vers = !fiche.vers; dessinerFiche(); };
  (function () { var m = $("champ-mois"); MOIS.forEach(function (n, i) { var o = document.createElement("option"); o.value = i + 1; o.textContent = n; m.appendChild(o); }); })();

  $("btn-nouvelle-serie").onclick = function () {
    var sel = $("serie-depuis"); sel.innerHTML = "";
    ref.series.forEach(function (x) { var o = document.createElement("option"); o.value = x.id; o.textContent = x.nom; sel.appendChild(o); });
    $("serie-nom").value = "";
    var radios = document.getElementsByName("serie-depart");
    radios[0].checked = true; sel.disabled = true;
    radios[1].disabled = ref.series.length === 0;
    for (var i = 0; i < radios.length; i++) radios[i].onchange = function () { sel.disabled = this.value !== "copie"; };
    ouvrirDialogue("dlg-serie", function (ok) {
      if (!ok) return;
      var depuis = !sel.disabled && sel.value ? parseInt(sel.value, 10) : null;
      api("POST", "/api/series", { nom: $("serie-nom").value, depuis_id: depuis }).then(function (s) {
        ref.series.push(s); choisirSerie(s);
      }).catch(alerte);
    });
    setTimeout(function () { $("serie-nom").focus(); }, 50);
  };
  $("btn-ajout-technique").onclick = function () {
    $("technique-nom").value = "";
    ouvrirDialogue("dlg-technique", function (ok) {
      if (!ok) return;
      api("POST", "/api/techniques", { nom: $("technique-nom").value }).then(function (t) {
        if (!ref.techniques.some(function (x) { return x.id === t.id; })) ref.techniques.push(t);
        if (fiche.techniques.indexOf(t.id) < 0) fiche.techniques.push(t.id);
        dessinerFiche();
      }).catch(alerte);
    });
    setTimeout(function () { $("technique-nom").focus(); }, 50);
  };

  $("btn-pret").onclick = function () {
    if (correction) {
      var b = this, id = correction.id, g = generation; b.disabled = true; b.textContent = "Enregistrement…";
      api("PUT", "/api/oeuvres/" + id + "/fiche", { titre: fiche.titre, serie_id: fiche.serie_id,
          annee: fiche.annee, mois: fiche.mois, vers: fiche.vers, techniques: fiche.techniques, lieu: fiche.lieu || "" })
        // le code peut changer (code provisoire « XX » devenu définitif) : on le reprend de la réponse
        .then(function () { retenirLieu(); return api("GET", "/api/catalogue/" + id); })
        .then(function (o) {
          if (g !== generation) return;            // parti entre-temps : c'est enregistré, on ne revient pas
          correction = null; historique.pop(); historique.pop();
          remplacerAdresse = true; montrerOeuvre(o);   // le code a pu changer : l'ancienne adresse est remplacée
        })
        .catch(alerte).then(function () { b.disabled = false; dessinerFiche(); });
      return;
    }
    var corps = { titre: fiche.titre, serie_id: fiche.serie_id, format: fiche.format, annee: fiche.annee,
                  mois: fiche.mois, vers: fiche.vers, techniques: fiche.techniques, lieu: fiche.lieu || "",
                  verso_de: versoDe ? versoDe.id : null };
    retenirLieu();
    var p = oeuvre && (oeuvre.etat === "attente" || oeuvre.etat === "verification")
      ? api("PUT", "/api/oeuvres/" + oeuvre.id, corps) : api("POST", "/api/oeuvres", corps);
    p.then(ici(function (o) { sansVerso(); ouvrirOeuvre(o); })).catch(alerte);
  };

  // ---------- scan & vérification ----------
  function resumeTexte(o) {
    var noms = o.techniques.map(function (id) { var t = ref.techniques.filter(function (x) { return x.id === id; })[0]; return t ? t.nom.toLowerCase() : ""; });
    var date = o.annee ? ((o.vers ? "vers " : "") + (o.mois ? MOIS[o.mois - 1] + " " : "") + o.annee) : "";
    return [o.verso_de ? "Verso" : "", o.titre || "Sans titre", o.serie ? "série « " + o.serie + " »" : "", noms.join(", "), date].filter(Boolean).join(" · ");
  }
  function ouvrirOeuvre(o) {
    oeuvre = o; correction = null;
    var enCours = o.parties.some(function (p) { return p.etat === "scan"; });
    var prets = o.parties.filter(function (p) { return p.etat === "pret"; });
    var erreur = o.parties.filter(function (p) { return p.etat === "erreur"; })[0];
    if (!o.plusieurs_parties && prets.length && !enCours && !erreur) return dessinerVerif(o, prets[0]);
    dessinerScan(o, enCours, erreur);
  }
  function dessinerScan(o, enCours, erreur) {
    afficher("scan", historique[historique.length - 1] === "scan");
    $("scan-resume").innerHTML = "<p class='fort'></p><button class='btn lien'>Modifier la fiche</button>";
    $("scan-resume").querySelector("p").textContent = resumeTexte(o);
    $("scan-resume").querySelector("button").onclick = function () { fiche = nouvelleFiche(o); fiche.titre = o.titre || ""; dessinerFiche(); afficher("fiche"); };
    $("scan-consignes").hidden = enCours;
    $("scan-en-cours").hidden = !enCours;
    $("scan-erreur").hidden = !erreur;
    if (erreur) $("scan-erreur").textContent = "Le scan n'a pas marché (" + (erreur.erreur || "erreur") + "). Vérifiez que l'imprimante est allumée, puis réessayez.";
    $("consigne-3").innerHTML = ref.pilotage ? "Touchez « Scanner »." : "Appuyez sur <b>« Œuvre »</b> sur l'écran de l'imprimante.";

    var prets = o.parties.filter(function (p) { return p.etat === "pret"; });
    var zone = $("parties"); zone.innerHTML = ""; $("parties-bloc").hidden = !o.plusieurs_parties;
    $("sens-droite").setAttribute("aria-pressed", o.sens !== "bas" ? "true" : "false");
    $("sens-bas").setAttribute("aria-pressed", o.sens === "bas" ? "true" : "false");
    if (o.plusieurs_parties) {
      prets.forEach(function (p) {
        var b = document.createElement("button"); b.className = "partie"; b.type = "button";
        b.innerHTML = "<img alt=''><span></span>";
        b.querySelector("img").src = p.apercu; b.querySelector("span").textContent = "Partie " + p.numero;
        b.onclick = function () { confirmer("Refaire la partie " + p.numero + " ?", function () { lancerScan(p.numero); }); };
        zone.appendChild(b);
      });
      var v = document.createElement("div"); v.className = "partie";
      v.innerHTML = "<div class='vide'>" + (prets.length + 1) + "</div><span>à scanner</span>"; zone.appendChild(v);
    }

    var act = $("actions-scan"); act.innerHTML = "";
    var aRevoir = !enCours && !erreur && o.plusieurs_parties && dessinerAlerte(prets);
    if (!aRevoir) $("scan-alerte").hidden = true;
    $("scan-consignes").hidden = enCours || aRevoir === "grave";
    if (enCours) { surveiller(); return; }
    if (aRevoir === "grave") return;         // d'abord décider pour ce scan, ensuite la suite
    var n = o.plusieurs_parties ? prets.length + 1 : 1;
    var libelle = o.plusieurs_parties ? "Scanner la partie " + n : "Scanner";
    if (erreur) libelle = "Réessayer le scan";
    var b = document.createElement("button"); b.className = "btn principal geant"; b.textContent = ref.pilotage ? libelle : "J'ai posé l'œuvre";
    b.onclick = function () { lancerScan(erreur ? erreur.numero : null); };
    act.appendChild(b);
    if (ref.depot_fichier) {
      var choix = document.createElement("input");
      choix.type = "file"; choix.accept = "image/jpeg,image/png,image/tiff,.tif,.tiff"; choix.hidden = true;
      choix.onchange = function () { if (choix.files[0]) envoyerFichier(choix.files[0], erreur ? erreur.numero : null); };
      var bf = document.createElement("button"); bf.className = "btn"; bf.textContent = "Utiliser un fichier";
      bf.onclick = function () { choix.click(); };
      act.appendChild(choix); act.appendChild(bf);
    }
    if (o.plusieurs_parties && prets.length) {
      var fin = document.createElement("button"); fin.className = "btn"; fin.textContent = "C'était la dernière · vérifier";
      fin.onclick = function () { verifierAssemblage(o); };
      act.appendChild(fin);
    }
  }
  // Juste après un scan : ce qui gênerait la fusion, tant que la page est encore sous la main.
  function dessinerAlerte(prets) {
    var p = prets.slice().sort(function (a, b) { return b.id - a.id; })[0];
    var al = p && p.controles.alertes, noms = al ? Object.keys(al) : [];
    if (!noms.length) return false;
    var grave = noms.some(function (k) { return al[k].grave; }), zone = $("scan-alerte");
    zone.innerHTML = "<h2></h2>"; zone.className = "carte a-refaire" + (grave ? "" : " legere"); zone.hidden = false;
    zone.querySelector("h2").textContent = grave ? "Partie " + p.numero + " : il vaut mieux refaire ce scan" : "Partie " + p.numero + " : une main est visible";
    noms.sort(function (a, b) { return (al[b].grave ? 1 : 0) - (al[a].grave ? 1 : 0); }).forEach(function (k) {
      var t = document.createElement("p"); t.textContent = al[k].texte; zone.appendChild(t);
    });
    if (!grave) {                            // une main au bord : presque tous les scans, on le dit sans arrêter
      var l = document.createElement("button"); l.type = "button"; l.className = "btn"; l.textContent = "Refaire le scan";
      l.onclick = function () { lancerScan(p.numero); }; zone.appendChild(l);
      return "legere";
    }
    var im = document.createElement("img"); im.src = p.apercu; im.alt = "Le scan de la partie " + p.numero; zone.appendChild(im);
    var conseil = document.createElement("p"); conseil.className = "discret";
    conseil.textContent = "Posez la page bien à plat, sans main sur la vitre, avec 3 à 5 cm de la partie précédente.";
    zone.appendChild(conseil);
    function bouton(texte, principal, action) {
      var b = document.createElement("button"); b.type = "button"; b.className = "btn" + (principal ? " principal geant" : "");
      b.textContent = texte; b.onclick = action; zone.appendChild(b);
    }
    bouton("Refaire le scan", true, function () { lancerScan(p.numero); });
    if (ref.depot_fichier) {
      var choix = document.createElement("input"); choix.type = "file"; choix.hidden = true; choix.accept = "image/jpeg,image/png,image/tiff,.tif,.tiff";
      choix.onchange = function () { if (choix.files[0]) envoyerFichier(choix.files[0], p.numero); }; zone.appendChild(choix);
      bouton("Remplacer par un fichier", false, function () { choix.click(); });
    }
    bouton("Garder ce scan et continuer", false, function () {
      api("POST", "/api/parties/" + p.id + "/garder").then(ici(ouvrirOeuvre)).catch(alerte);
    });
    zone.scrollIntoView({ block: "start" });
    return "grave";
  }
  function lancerScan(refaire) {
    var url = "/api/oeuvres/" + oeuvre.id + "/scanner" + (refaire ? "?refaire=" + refaire : "");
    api("POST", url).then(ici(ouvrirOeuvre)).catch(alerte);
  }
  function envoyerFichier(f, refaire) {
    var fd = new FormData(); fd.append("fichier", f);
    $("scan-consignes").hidden = true; $("scan-alerte").hidden = true; $("scan-en-cours").hidden = false; $("actions-scan").innerHTML = "";
    $("scan-en-cours").querySelector("p").innerHTML = "Envoi du fichier…<br><span class='discret'>" + Math.round(f.size / 1e6) + " Mo</span>";
    var url = "/api/oeuvres/" + oeuvre.id + "/fichier" + (refaire ? "?refaire=" + refaire : "");
    var g = generation;
    fetch(url, { method: "POST", body: fd }).then(function (r) {
      return r.json().then(function (j) { if (!r.ok) throw new Error(j.detail || "Erreur"); return j; });
    }).then(function (o) {
      $("scan-en-cours").querySelector("p").innerHTML = "Scan en cours…<br><span class='discret'>Ne bougez pas l'œuvre.</span>";
      if (g === generation) ouvrirOeuvre(o);
    }).catch(function (e) { if (g !== generation) return; alerte(e); ouvrirOeuvre(oeuvre); });
  }
  function surveiller() {
    clearTimeout(minuteur);
    var g = generation;   // lu avant l'attente : un Retour pendant l'attente annule le suivi
    minuteur = setTimeout(function () {
      api("GET", "/api/oeuvres/" + oeuvre.id).then(function (o) { if (g === generation) ouvrirOeuvre(o); })
        .catch(function () { if (g === generation) surveiller(); });
    }, 1500);
  }
  function verifierAssemblage(o) {
    afficher("verif");
    $("verif-calcul").hidden = false; $("verif-figure").hidden = true;
    var g = generation;
    api("POST", "/api/oeuvres/" + o.id + "/assembler").then(function (o2) { oeuvre = o2; if (g === generation) dessinerVerif(o2); })
      .catch(function (e) { $("verif-calcul").hidden = true; if (g !== generation) return; alerte(e); dessinerScan(o, false, null); });
  }
  function ajouterControle(ul, ok, texte) {
    var li = document.createElement("li"); li.className = ok ? "ok" : "alerte"; li.textContent = texte; ul.appendChild(li);
  }
  function dessinerVerif(o, choisie) {
    oeuvre = o;
    if ($("ecran-verif").hidden) afficher("verif");
    var parties = o.parties.filter(function (x) { return x.etat === "pret"; });
    var multi = o.plusieurs_parties && parties.length > 1;
    if (multi && !o.assemblage) return verifierAssemblage(o);
    var p = parties[0];
    $("verif-calcul").hidden = true; $("verif-figure").hidden = false;
    var apercu = multi ? o.assemblage.apercu : p.apercu;
    $("verif-apercu").src = apercu;
    $("verif-apercu").onclick = function () { Visionneuse.ouvrir(apercu, multi ? null : p.id); };
    $("verif-detail-bloc").hidden = multi;
    if (!multi) {
      $("verif-detail").src = p.detail;
      $("verif-detail").onclick = function () { Visionneuse.ouvrir(p.apercu, p.id); };
    }
    $("btn-cadrage").hidden = multi;
    $("btn-cadrage").onclick = function () { ouvrirCadrage(p); };
    $("verif-resume").innerHTML = "<p class='fort'></p>";
    $("verif-resume").querySelector("p").textContent = resumeTexte(o);

    // vignettes des parties (multi) : toucher = ajuster le cadrage de cette partie
    $("verif-parties-bloc").hidden = !multi;
    var zp = $("verif-parties"); zp.innerHTML = "";
    var douteuses = multi ? o.assemblage.douteuses : [];
    if (multi) parties.forEach(function (x) {
      var b = document.createElement("button"); b.type = "button"; b.className = "partie";
      b.innerHTML = "<img alt=''><span></span>";
      b.querySelector("img").src = x.apercu;
      b.querySelector("span").textContent = "Partie " + x.numero;
      b.onclick = function () { ouvrirCadrage(x); };
      zp.appendChild(b);
    });

    var ul = $("verif-controles"); ul.innerHTML = "";
    var larg = 0, haut = 0;
    parties.forEach(function (x) {
      ["bords", "nettete", "lumiere", "redresse"].forEach(function (k) {
        var c = x.controles[k]; if (!c) return;
        if (multi && c.ok) return;
        ajouterControle(ul, c.ok, (multi ? "Partie " + x.numero + " : " : "") + c.texte);
      });
      larg += x.largeur_px / x.dpi * 2.54; haut = Math.max(haut, x.hauteur_px / x.dpi * 2.54);
    });
    if (multi) {
      (o.assemblage.avertissements || []).forEach(function (t) { ajouterControle(ul, false, t); });
      douteuses.forEach(function (n) {
        ajouterControle(ul, false, "Raccord incertain entre les parties " + n + " et " + (n + 1) +
          " (pas assez de dessin dans la zone commune) : la jointure est estimée, vérifiez-la en zoomant.");
      });
      if (!ul.children.length) ajouterControle(ul, true, "Les " + parties.length + " parties sont bien raccordées");
      // dimensions de l'image assemblée, à l'échelle de la première partie
      var ech = parties[0].largeur_px / o.assemblage.largeurs_apercu[0] / parties[0].dpi * 2.54;
      var js = o.assemblage.jointures, sensBas = o.sens === "bas";
      var L = 0, Hm = 0;
      o.assemblage.largeurs_apercu.forEach(function (w, i) {
        var h = o.assemblage.hauteurs_apercu[i];
        var rec = i > 0 ? o.assemblage.recouvrements[i - 1] : 0;
        if (sensBas) { L += h - rec; Hm = Math.max(Hm, w); } else { L += w - rec; Hm = Math.max(Hm, h); }
      });
      larg = sensBas ? Hm * ech : L * ech; haut = sensBas ? L * ech : Hm * ech;
    }
    $("verif-dimensions").textContent = "Dimensions mesurées : " + larg.toFixed(1).replace(".", ",") + " × " + haut.toFixed(1).replace(".", ",") + " cm";
    $("btn-refaire").textContent = o.plusieurs_parties ? "Revenir aux parties" : "Refaire le scan";
  }
  function ouvrirCadrage(p) {
    afficher("cadrage");
    Cadrage.ouvrir(p, function (cad, auto) {
      var b = $("cad-ok"); b.disabled = true; b.textContent = "Application…";
      var url = "/api/parties/" + p.id + "/cadrage" + (auto ? "?auto=true" : "");
      api("PUT", url, auto ? undefined : cad).then(ici(function (o) {
        historique.pop(); dessinerVerif(o);
      })).catch(alerte).then(function () { b.disabled = false; b.textContent = "Appliquer"; });
    }, function () { historique.pop(); dessinerVerif(oeuvre); });
  }
  function changerSens(sens) {
    api("PUT", "/api/oeuvres/" + oeuvre.id + "/sens", { sens: sens }).then(ici(function (o) { dessinerScan(o, false, null); })).catch(alerte);
  }
  $("sens-droite").onclick = function () { changerSens("droite"); };
  $("sens-bas").onclick = function () { changerSens("bas"); };
  $("btn-refaire").onclick = function () {
    if (oeuvre.plusieurs_parties) return dessinerScan(oeuvre, false, null);
    lancerScan(1);
  };
  $("btn-annuler").onclick = function () {
    confirmer("Annuler cette œuvre ? Le scan ne sera pas enregistré.", function () {
      api("POST", "/api/oeuvres/" + oeuvre.id + "/annuler").then(function () { afficher("accueil"); }).catch(alerte);
    });
  };
  // L'enregistrement tourne sur le Pi en tâche de fond (plusieurs minutes pour un long leporello) :
  // on suit son avancement ; recharger la page ou recliquer ne relance rien.
  var suiviValider = 0;
  $("btn-valider").onclick = function () {
    var b = this, id = oeuvre.id, g = generation, n = ++suiviValider;
    b.disabled = true; b.textContent = "Enregistrement…";
    function fini() { if (n === suiviValider) { b.disabled = false; b.textContent = "Valider · œuvre suivante"; } }
    function suivre(o) {
      if (n !== suiviValider) return;              // un suivi plus récent a pris le relais
      if (g !== generation) { fini(); return; }   // parti ailleurs : l'enregistrement continue sur le Pi, sans nous ramener ici
      if (o.etat === "validee") {
        oeuvre = o; fini();
        $("fin-code").textContent = o.code;
        $("fin-vignette").src = "/media/web/" + o.code + "-480.webp";
        afficher("fin");
        return;
      }
      var e = o.enregistrement;
      if (e && e.etat === "erreur") { fini(); alerte(new Error(e.message)); return; }
      if (e && e.etat === "en_cours") {
        var m = Math.floor(e.duree / 60), sec = ("0" + (e.duree % 60)).slice(-2);
        b.textContent = (e.etape || "Enregistrement") + "… " + m + ":" + sec;
      }
      setTimeout(function () {
        // le Pi peut être lent à répondre pendant le calcul : on réessaie sans s'arrêter
        api("GET", "/api/oeuvres/" + id).then(suivre, function () { suivre(o); });
      }, 3000);
    }
    api("POST", "/api/oeuvres/" + id + "/valider").then(suivre).catch(function (err) { fini(); alerte(err); });
  };
  $("btn-suivante").onclick = function () {
    var garde = oeuvre.serie_id ? oeuvre : {};   // mode série : on garde les choix
    fiche = nouvelleFiche(garde);
    oeuvre = null; correction = null; sansVerso();
    $("mode-serie").hidden = !garde.serie_id;
    dessinerFiche(); afficher("fiche");
  };
  $("btn-terminer").onclick = function () { afficher("accueil"); };

  // ---------- dialogues ----------
  function ouvrirDialogue(id, rappel) {
    var d = $(id);
    d.onclose = function () { rappel(d.returnValue === "ok" || d.returnValue === "oui"); };
    d.returnValue = ""; d.showModal();
  }
  function confirmer(texte, siOui) {
    $("confirmer-texte").textContent = texte;
    ouvrirDialogue("dlg-confirmer", function (ok) { if (ok) siOui(); });
  }
  function alerte(e) { if (e && e.message && $("hors-ligne").hidden) window.alert(e.message); }

  // ---------- à jour tout seul ----------
  // Un nom changé ailleurs (autre appareil, ou fiche renommée sur le site) apparaît sans recharger la page :
  // l'appli relit une petite empreinte toutes les 10 s et, si elle a changé, redessine l'écran ouvert.
  // Rien ne bouge pendant une saisie ou un scan, ni quand une fenêtre de dialogue est ouverte.
  var versionVue = null;
  function ecranOuvert() {
    var e = ["accueil","catalogue","dossiers","oeuvre","fiche"].filter(function (n) { return !$("ecran-" + n).hidden; });
    return e[0] || null;
  }
  function enPlace(fn) { silencieux = true; try { return fn(); } finally { silencieux = false; } }
  function rafraichir() {
    var ecran = ecranOuvert();
    api("GET", "/api/referentiel").then(function (r) {
      ref = r;
      if (ecran === "fiche") { var y = window.scrollY; dessinerFiche(); window.scrollTo(0, y); }
    }).catch(function () {});
    if (document.querySelector("dialog[open]")) return;
    if (ecran === "accueil") chargerAccueil();
    else if (ecran === "catalogue") chercher();
    else if (ecran === "dossiers") { var y = window.scrollY; ouvrirDossier(dossierCourant); setTimeout(function () { window.scrollTo(0, y); }, 300); }
    else if (ecran === "oeuvre" && oeuvreAffichee) {
      var id = oeuvreAffichee.id;
      api("GET", "/api/catalogue/" + id).then(ici(function (o) {
        if (oeuvreAffichee && oeuvreAffichee.id === id && ecranOuvert() === "oeuvre") {
          var y = window.scrollY; enPlace(function () { montrerOeuvre(o); }); window.scrollTo(0, y);
        }
      })).catch(function () {});
    }
  }
  function verifierVersion() {
    if (document.hidden) return;
    api("GET", "/api/version").then(function (r) {
      if (versionVue !== null && r.version !== versionVue) rafraichir();
      versionVue = r.version;
    }).catch(function () {});
  }
  setInterval(verifierVersion, 10000);
  verifierVersion();   // empreinte de départ
  document.addEventListener("visibilitychange", verifierVersion);

  // ---------- démarrage ----------
  function demarrer() {
    api("GET", "/api/referentiel").then(function (r) { ref = r; route(); })
      .catch(function () { setTimeout(demarrer, 3000); });
  }
  demarrer();
})();
