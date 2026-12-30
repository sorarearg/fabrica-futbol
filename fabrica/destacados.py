"""Palabras clave grandes: cuando el narrador dice una cifra o un nombre propio, esa palabra salta en grande
arriba de los subtítulos (caja amarilla, letra negra, golpe de escala) durante ~1 segundo.

Pieza compartida entre fábricas: solo necesita la lista de palabras con tiempos que ya arma la voz
([inicio, fin, texto, n_escena]) y devuelve líneas de diálogo ASS para sumar al archivo de subtítulos.
Si algo falla, devuelve [] y el video sale como siempre."""
import re

NUM = re.compile(r"\d")
CIFRA_PAL = {"mil", "millón", "millones", "millon", "dólares", "dolares", "euros", "pesos", "goles", "títulos",
             "titulos", "copas", "partidos", "años"}
NUMEROS_DICHOS = {"dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve", "diez", "once", "doce",
                  "veinte", "treinta", "cuarenta", "cincuenta", "cien", "cientos", "mil", "millones"}
NO_NOMBRE = {"el", "la", "los", "las", "un", "una", "y", "pero", "en", "de", "del", "con", "por", "para", "que",
             "mirá", "che", "sí", "no", "ahí", "así", "este", "esta", "ese", "esa", "después", "cuando", "como"}


def _t(seg):
    seg = max(0.0, seg)
    h, r = divmod(seg, 3600)
    m, s = divmod(r, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _limpia(w):
    return w.strip(".,;:!?¡¿\"'()…")


def candidatas(palabras):
    """Elige qué mostrar en grande: cifras (con la palabra que las acompaña) y nombres propios
    que no arrancan una oración. Devuelve [(inicio, texto)]."""
    elegidas = []
    for i, p in enumerate(palabras):
        w = _limpia(p[2])
        if not w:
            continue
        prev = palabras[i - 1][2] if i else "."
        inicio_oracion = i == 0 or re.search(r"[.!?…]$", prev) or palabras[i - 1][3] != p[3]
        sig = _limpia(palabras[i + 1][2]).lower() if i + 1 < len(palabras) else ""
        if NUM.search(w) or (w.lower() in NUMEROS_DICHOS and sig in CIFRA_PAL):
            txt = w + (" " + sig if sig in CIFRA_PAL else "")
            elegidas.append((p[0], txt))
        elif w[0].isupper() and not inicio_oracion and w.lower() not in NO_NOMBRE and len(w) >= 4:
            # nombre de dos palabras seguidas con mayúscula ("Wenceslao Casares")
            sig_raw = _limpia(palabras[i + 1][2]) if i + 1 < len(palabras) else ""
            if sig_raw[:1].isupper() and palabras[i + 1][3] == p[3]:
                w = w + " " + sig_raw
            elegidas.append((p[0], w))
    # no amontonar: como mucho una cada 2,5 segundos y nunca el mismo texto dos veces
    filtradas, ultimo, vistos = [], -99.0, set()
    for ini, txt in elegidas:
        clave = txt.lower()
        if ini - ultimo >= 2.0 and clave not in vistos:
            filtradas.append((ini, txt))
            ultimo = ini
            vistos.add(clave)
    return filtradas


ESTILO = ("Style: Destacado,{fuente},150,&H00111111,&H00111111,&H0000D4FF,&H64000000,1,0,0,0,100,100,1,0,3,26,0,"
          "5,60,60,0,1")


def lineas(palabras, desde=0.0, y=860, x=540, dur=1.0):
    """Diálogos ASS de las palabras destacadas (estilo 'Destacado', que hay que sumar al encabezado)."""
    try:
        out = []
        for ini, txt in candidatas(palabras):
            if ini < desde:
                continue
            efecto = ("{\\pos(%d,%d)\\fscx40\\fscy40\\t(0,120,\\fscx118\\fscy118)\\t(120,220,\\fscx100\\fscy100)"
                      "\\fad(0,180)}" % (x, y))
            out.append(f"Dialogue: 4,{_t(ini - 0.05)},{_t(ini + dur)},Destacado,,0,0,0,,{efecto}{txt.upper()}")
        return out
    except Exception:  # noqa
        return []


def _norm(t):
    import unicodedata
    t = "".join(c for c in unicodedata.normalize("NFD", str(t).lower()) if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9]", "", t)


def lineas_marcadas(palabras, marcas, desde=0.0, y=860, x=540, dur=1.0):
    """Muestra en grande lo que el guionista marcó en cada escena (marcas = {n_escena: texto}).
    Aparece cuando se dice la palabra (si coincide) o al empezar la escena; una cada 2 s como mucho."""
    try:
        out, ultimo = [], -99.0
        for esc, txt in sorted(marcas.items()):
            de_esc = [p for p in palabras if p[3] == esc]
            if not de_esc or not txt:
                continue
            claves = {_norm(w) for w in str(txt).split() if len(_norm(w)) >= 3}
            ini = next((p[0] for p in de_esc if _norm(p[2]) in claves), de_esc[0][0] + 0.3)
            if ini < desde or ini - ultimo < 2.0:
                continue
            ultimo = ini
            efecto = ("{\\pos(%d,%d)\\fscx40\\fscy40\\t(0,120,\\fscx118\\fscy118)\\t(120,220,\\fscx100\\fscy100)"
                      "\\fad(0,180)}" % (x, y))
            out.append(f"Dialogue: 4,{_t(ini - 0.05)},{_t(ini + dur)},Destacado,,0,0,0,,{efecto}{str(txt).upper()}")
        return out
    except Exception:  # noqa
        return []
