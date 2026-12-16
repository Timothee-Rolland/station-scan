"""Métadonnées inscrites dans les fichiers : EXIF (lu partout) + XMP/IPTC (champs « œuvre d'art »).

Le catalogue reste la référence ; ces métadonnées permettent de reconnaître un fichier
qui circule hors du catalogue (galerie, disque, site).
"""
from __future__ import annotations

from datetime import datetime
from xml.sax.saxutils import escape

from PIL import Image

from . import config

MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
        "septembre", "octobre", "novembre", "décembre"]


def date_texte(o: dict) -> str:
    if not o.get("annee"):
        return ""
    t = (f"{MOIS[o['mois'] - 1]} " if o.get("mois") else "") + str(o["annee"])
    return ("vers " + t) if o.get("vers") else t


def date_iso(o: dict) -> str:
    if not o.get("annee"):
        return ""
    return f"{o['annee']}-{o['mois']:02d}" if o.get("mois") and not o.get("vers") else str(o["annee"])


def description(o: dict) -> dict:
    """Tout ce qu'on inscrit, à partir de la fiche (o) enrichie de 'serie' et 'techniques_noms'."""
    titre = o.get("titre") or "Sans titre"
    morceaux = [titre]
    if o.get("serie"):
        morceaux.append(f"série « {o['serie']} »")
    if o.get("techniques_noms"):
        morceaux.append(", ".join(t.lower() for t in o["techniques_noms"]))
    if date_texte(o):
        morceaux.append(date_texte(o))
    if o.get("largeur_cm") and o.get("hauteur_cm"):
        morceaux.append(f"{o['largeur_cm']:.1f} × {o['hauteur_cm']:.1f} cm".replace(".", ","))
    return {
        "code": o["code"], "titre": titre, "serie": o.get("serie") or "",
        "techniques": o.get("techniques_noms") or [], "date": date_texte(o), "date_iso": date_iso(o),
        "dimensions": morceaux[-1] if o.get("largeur_cm") else "",
        "lieu": o.get("lieu") or "",
        "legende": f"{config.ARTISTE} — " + " · ".join(morceaux) + f" — réf. {o['code']}",
        "artiste": config.ARTISTE, "numerisee_le": str(o.get("validee_le") or ""),
        "droits": f"© {config.ARTISTE}, tous droits réservés",
    }


def _u(t: str) -> bytes:
    # EXIF ne prévoit que l'ASCII : on écrit de l'UTF-8 comme exiftool, lu correctement par macOS.
    return t.encode("utf-8")


def exif(d: dict, dpi: int | None, partie: str = "") -> Image.Exif:
    e = Image.Exif()
    e[0x010E] = _u(d["legende"] + (f" ({partie})" if partie else ""))   # ImageDescription
    e[0x013B] = _u(d["artiste"])                                        # Artist
    e[0x8298] = _u(d["droits"])                                         # Copyright
    e[0x0131] = "Station de scan atelier"                             # Software
    maintenant = datetime.now().strftime("%Y:%m:%d %H:%M:%S")
    e[0x0132] = maintenant                                            # DateTime
    ifd = e.get_ifd(0x8769)
    # DateTimeOriginal = date du scan : gardée quand la fiche est corrigée plus tard
    j = d.get("numerisee_le") or ""
    ifd[0x9003] = (j[:10].replace("-", ":") + " " + (j[11:19] or "00:00:00")) if j else maintenant
    if dpi:
        e[0x011A] = e[0x011B] = dpi
        e[0x0128] = 2                                                 # pouces
    return e


def xmp(d: dict, dpi: int | None, partie: str = "") -> bytes:
    x = lambda s: escape(str(s))
    alt = lambda s: f'<rdf:Alt><rdf:li xml:lang="x-default">{x(s)}</rdf:li></rdf:Alt>'
    mots = [d["code"], d["serie"], *d["techniques"]]
    sujets = "".join(f"<rdf:li>{x(m)}</rdf:li>" for m in mots if m)
    paquet = f'''<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:dc="http://purl.org/dc/elements/1.1/"
    xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/"
    xmlns:xmpRights="http://ns.adobe.com/xap/1.0/rights/"
    xmlns:Iptc4xmpExt="http://iptc.org/std/Iptc4xmpExt/2008-02-29/"
    xmlns:xmp="http://ns.adobe.com/xap/1.0/"
    photoshop:Headline="{x(d['titre'])}"
    photoshop:Credit="{x(d['artiste'])}"
    photoshop:Source="Station de scan atelier"
    {f'photoshop:DateCreated="{x(d["date_iso"])}"' if d["date_iso"] else ""}
    xmpRights:Marked="True"
    xmp:CreatorTool="Station de scan atelier">
   <dc:title>{alt(d['titre'] + (f' ({partie})' if partie else ''))}</dc:title>
   <dc:creator><rdf:Seq><rdf:li>{x(d['artiste'])}</rdf:li></rdf:Seq></dc:creator>
   <dc:rights>{alt(d['droits'])}</dc:rights>
   <dc:description>{alt(d['legende'])}</dc:description>
   <dc:identifier>{x(d['code'])}</dc:identifier>
   <dc:subject><rdf:Bag>{sujets}</rdf:Bag></dc:subject>
   <Iptc4xmpExt:ArtworkOrObject>
    <rdf:Bag>
     <rdf:li rdf:parseType="Resource">
      <Iptc4xmpExt:AOTitle>{alt(d['titre'])}</Iptc4xmpExt:AOTitle>
      <Iptc4xmpExt:AOCreator><rdf:Seq><rdf:li>{x(d['artiste'])}</rdf:li></rdf:Seq></Iptc4xmpExt:AOCreator>
      {f"<Iptc4xmpExt:AODateCreated>{x(d['date_iso'])}</Iptc4xmpExt:AODateCreated>" if d['date_iso'] else ""}
      {f"<Iptc4xmpExt:AOCircaDateCreated>{x(d['date'])}</Iptc4xmpExt:AOCircaDateCreated>" if d['date'].startswith('vers') else ""}
      <Iptc4xmpExt:AOSourceInvNo>{x(d['code'])}</Iptc4xmpExt:AOSourceInvNo>
      <Iptc4xmpExt:AOSource>Atelier {x(d['artiste'])}</Iptc4xmpExt:AOSource>
      <Iptc4xmpExt:AOCopyrightNotice>{x(d['droits'])}</Iptc4xmpExt:AOCopyrightNotice>
      {f"<Iptc4xmpExt:AOPhysicalDescription>{alt(', '.join(d['techniques']) + (' — ' + d['dimensions'] if d['dimensions'] else ''))}</Iptc4xmpExt:AOPhysicalDescription>" if d['techniques'] or d['dimensions'] else ""}
     </rdf:li>
    </rdf:Bag>
   </Iptc4xmpExt:ArtworkOrObject>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>'''
    return paquet.encode("utf-8")


def reecrire_png(chemin, exif_bytes: bytes, xmp_bytes: bytes, icc: bytes = b"", dpi: int | None = None) -> None:
    """Remplace les métadonnées d'un PNG sans toucher à l'image. Recopie par morceaux : un leporello
    pèse plusieurs centaines de Mo. Profil couleur et définition sont gardés s'ils ne sont pas donnés."""
    import shutil
    import struct
    import zlib
    from pathlib import Path
    chemin = Path(chemin)

    def bloc(nom: bytes, charge: bytes) -> bytes:
        return struct.pack(">I", len(charge)) + nom + charge + struct.pack(">I", zlib.crc32(nom + charge))

    nouveaux = []
    if icc:
        nouveaux.append(bloc(b"iCCP", b"sRGB\x00\x00" + zlib.compress(icc)))
    if dpi:
        m = round(dpi / 0.0254)
        nouveaux.append(bloc(b"pHYs", struct.pack(">IIB", m, m, 1)))
    if exif_bytes:
        nouveaux.append(bloc(b"eXIf", exif_bytes[6:] if exif_bytes.startswith(b"Exif\x00\x00") else exif_bytes))
    if xmp_bytes:
        nouveaux.append(bloc(b"iTXt", b"XML:com.adobe.xmp\x00\x00\x00\x00\x00" + xmp_bytes))
    tmp = chemin.with_suffix(chemin.suffix + ".tmp")
    with open(chemin, "rb") as e, open(tmp, "wb") as s:
        signature = e.read(8)
        if signature != b"\x89PNG\r\n\x1a\n":
            raise ValueError("pas un PNG")
        s.write(signature)
        while True:
            tete = e.read(8)
            if len(tete) < 8:
                raise ValueError("PNG tronqué")
            n, nom = struct.unpack(">I", tete[:4])[0], tete[4:]
            if nom == b"IDAT":                # début de l'image : le reste est recopié tel quel
                s.write(tete)
                shutil.copyfileobj(e, s, 4 << 20)
                break
            corps = e.read(n + 4)
            ancien = (nom == b"eXIf" or (nom == b"iTXt" and corps.startswith(b"XML:com.adobe.xmp"))
                      or (icc and nom in (b"iCCP", b"sRGB", b"gAMA", b"cHRM")) or (dpi and nom == b"pHYs"))
            if not ancien:
                s.write(tete + corps)
            if nom == b"IHDR":
                for b in nouveaux:
                    s.write(b)
    tmp.replace(chemin)


def reecrire(chemin, exif_bytes: bytes, xmp_bytes: bytes) -> None:
    """Remplace les métadonnées d'un fichier sans toucher à l'image, selon son format."""
    ecrire = {".png": reecrire_png, ".webp": reecrire_webp}.get(str(chemin)[str(chemin).rfind("."):], reecrire_jpeg)
    ecrire(chemin, exif_bytes, xmp_bytes)


def reecrire_webp(chemin, exif_bytes: bytes, xmp_bytes: bytes) -> None:
    """Remplace l'EXIF et le XMP d'un WebP sans toucher à l'image (aucune recompression)."""
    import struct
    from pathlib import Path
    chemin = Path(chemin)
    data = chemin.read_bytes()
    if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ValueError("pas un WebP")
    blocs, i = [], 12
    while i + 8 <= len(data):
        n = struct.unpack("<I", data[i + 4:i + 8])[0]
        if i + 8 + n > len(data):
            raise ValueError("WebP tronqué")
        blocs.append((data[i:i + 4], data[i + 8:i + 8 + n]))
        i += 8 + n + (n & 1)
    if blocs[0][0] != b"VP8X":        # fichier sans métadonnées : il lui faut un en-tête étendu
        with Image.open(chemin) as im:
            l, h, alpha = im.width - 1, im.height - 1, im.mode == "RGBA"
        blocs.insert(0, (b"VP8X", bytes([0x10 if alpha else 0, 0, 0, 0]) + l.to_bytes(3, "little") + h.to_bytes(3, "little")))
    tete = bytearray(blocs[0][1])
    tete[0] |= 0x08 | 0x04            # annonce EXIF et XMP
    if exif_bytes.startswith(b"Exif\x00\x00"):
        exif_bytes = exif_bytes[6:]
    blocs = ([(b"VP8X", bytes(tete))] + [b for b in blocs[1:] if b[0] not in (b"EXIF", b"XMP ")]
             + [(b"EXIF", exif_bytes), (b"XMP ", xmp_bytes)])
    corps = b"WEBP" + b"".join(nom + struct.pack("<I", len(c)) + c + b"\0" * (len(c) & 1) for nom, c in blocs)
    tmp = chemin.with_suffix(".tmp.webp")
    tmp.write_bytes(b"RIFF" + struct.pack("<I", len(corps)) + corps)
    tmp.replace(chemin)


def reecrire_jpeg(chemin, exif_bytes: bytes, xmp_bytes: bytes, icc: bytes = b"") -> None:
    """Remplace l'EXIF et le XMP d'un JPEG sans toucher à l'image (aucune recompression).
    `icc` : profil couleur à inscrire aussi, pour un JPEG qui n'en a pas."""
    from pathlib import Path
    chemin = Path(chemin)
    data = chemin.read_bytes()
    if data[:2] != b"\xff\xd8":
        raise ValueError("pas un JPEG")
    i, garde = 2, []
    while i < len(data):
        if data[i] != 0xFF:
            raise ValueError("JPEG illisible")
        marqueur = data[i + 1]
        if marqueur == 0xDA:          # début des données d'image : on garde tout le reste tel quel
            break
        longueur = int.from_bytes(data[i + 2:i + 4], "big")
        segment = data[i:i + 2 + longueur]
        contenu = segment[4:]
        ancien = marqueur == 0xE1 and (contenu.startswith(b"Exif\x00") or contenu.startswith(b"http://ns.adobe.com/xap/1.0/\x00"))
        if not ancien:
            garde.append(segment)
        i += 2 + longueur
    def app1(charge: bytes) -> bytes:
        if len(charge) + 2 > 0xFFFF:
            raise ValueError("métadonnées trop longues")
        return b"\xff\xe1" + (len(charge) + 2).to_bytes(2, "big") + charge
    nouveaux = [app1(exif_bytes), app1(b"http://ns.adobe.com/xap/1.0/\x00" + xmp_bytes)]
    if icc:
        charge = b"ICC_PROFILE\x00\x01\x01" + icc
        nouveaux.append(b"\xff\xe2" + (len(charge) + 2).to_bytes(2, "big") + charge)
    # après APP0 (JFIF) s'il existe, sinon tout de suite après SOI
    pos = 1 if garde and garde[0][:2] == b"\xff\xe0" else 0
    sortie = b"\xff\xd8" + b"".join(garde[:pos] + nouveaux + garde[pos:]) + data[i:]
    tmp = chemin.with_suffix(chemin.suffix + ".tmp")
    tmp.write_bytes(sortie)
    tmp.replace(chemin)
