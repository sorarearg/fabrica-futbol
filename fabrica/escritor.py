"""Escribe el guion, el carrusel y los textos con Gemini (clave gratuita de Google AI Studio)."""
import json
import re

from . import util

API = "https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent"
EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF☀-➿️]")


def _prompt(nombre):
    return (util.RAIZ / "prompts" / nombre).read_text(encoding="utf-8")


def _json_de(texto):
    t = re.sub(r"```(?:json)?", "", texto or "").strip()
    a, b = t.find("{"), t.rfind("}")
    if a < 0 or b < 0:
        raise ValueError("La IA no devolvió JSON: " + t[:200])
    return json.loads(t[a:b + 1])


LISTA = "https://generativelanguage.googleapis.com/v1beta/models"
_DESCARTAR = ("image", "tts", "audio", "live", "embed", "native", "exp", "computer", "robotics", "vision", "omni")
# Motivos por los que Google bloquea el pedido por su contenido (no tiene sentido probar otro modelo)
BLOQUEOS = ("PROHIBITED_CONTENT", "SAFETY", "BLOCKLIST", "SPII", "OTHER", "IMAGE_SAFETY", "RECITATION")
_SEGURIDAD = [{"category": c, "threshold": "BLOCK_ONLY_HIGH"} for c in
              ("HARM_CATEGORY_HARASSMENT", "HARM_CATEGORY_HATE_SPEECH", "HARM_CATEGORY_SEXUALLY_EXPLICIT",
               "HARM_CATEGORY_DANGEROUS_CONTENT")]


class Bloqueado(RuntimeError):
    """Google rechazó el pedido por su contenido (pasa con el pedido, no con el modelo)."""
_modelo_ok = None  # el primer modelo que anduvo en esta ejecución se reusa


def _version(nombre):
    m = re.search(r"gemini-(\d+(?:\.\d+)?)", nombre)
    return float(m.group(1)) if m else 0.0


def _descubrir(clave):
    """Pide a Google la lista de modelos vigentes y ordena los Flash del más nuevo al más viejo.
    Así, cuando Google retire un modelo, la fábrica encuentra sola el reemplazo."""
    try:
        r = util.pedir("GET", LISTA, headers={"x-goog-api-key": clave}, params={"pageSize": 1000}, timeout=60)
        modelos = r.json().get("models", []) if r is not None and r.status_code == 200 else []
    except Exception as e:  # noqa
        util.log("No pude listar los modelos de Gemini:", util.ocultar(str(e)))
        return []
    nombres = []
    for m in modelos:
        n = m.get("name", "").split("/")[-1]
        if ("generateContent" in m.get("supportedGenerationMethods", []) and "flash" in n
                and not any(x in n for x in _DESCARTAR)):
            nombres.append(n)
    # primero Flash común, después Lite; dentro de cada grupo, estable antes que preview y versión más nueva primero
    nombres.sort(key=lambda n: ("lite" in n, "preview" in n, -_version(n), n))
    return nombres


ULTIMAS_FUENTES = []  # páginas que usó Gemini en la última búsqueda con Google
PRODUCCION_ELEGIDA = []  # serie o película del catálogo usada en el guion de hoy
NOTA_ELEGIDA = []  # nota del buzón usada hoy
RESERVA_ELEGIDA = []  # ids de anécdotas de la reserva que se le pasaron a la IA


def _cuerpo(sistema, usuario, temperatura, modelo, con_pensamiento, con_seguridad=True, buscar=False):
    gen = {"maxOutputTokens": 32768}
    if not buscar:  # la búsqueda con Google no se puede combinar con el modo JSON estricto
        gen["responseMimeType"] = "application/json"
    moderno = "latest" in modelo or _version(modelo) >= 3
    if moderno:
        # Gemini 3+: Google recomienda temperatura 1.0 y, si no se aclara, piensa "a fondo" y gasta
        # todo el cupo de salida pensando. Con nivel bajo alcanza para guiones cortos.
        if con_pensamiento:
            gen["thinkingConfig"] = {"thinkingLevel": util.config().get("gemini_pensamiento", "low")}
    else:
        gen["temperature"] = temperatura
    cuerpo = {
        "systemInstruction": {"parts": [{"text": sistema}]},
        # usuario puede ser texto o una lista de partes (texto + imágenes)
        "contents": [{"role": "user", "parts": usuario if isinstance(usuario, list) else [{"text": usuario}]}],
        "generationConfig": gen,
    }
    if con_seguridad:
        cuerpo["safetySettings"] = _SEGURIDAD
    if buscar:
        cuerpo["tools"] = [{"google_search": {}}]
    return cuerpo


def _mensaje(r):
    try:
        return r.json()["error"]["message"][:220]
    except Exception:  # noqa
        return (getattr(r, "text", "") or "")[:220]


_BUSQUEDA = {"anda": None, "aviso": False}


def gemini(sistema, usuario, temperatura=0.9, buscar=False, sin_busqueda_ok=False):
    """buscar=True: Gemini busca en Google antes de responder (gratis dentro del cupo diario del nivel gratuito).
    Si la búsqueda no está disponible y sin_busqueda_ok=True, responde con lo que sabe (solo para temas históricos)."""
    if buscar and not util.config().get("usar_busqueda_google", False):
        _BUSQUEDA["anda"] = False  # apagada en config.json: ni lo intenta (no pierde tiempo)
    if buscar:
        if _BUSQUEDA["anda"] is not False:
            try:
                r = _gemini(sistema, usuario, temperatura, True)
                _BUSQUEDA["anda"] = True
                return r
            except Bloqueado:
                raise
            except Exception as e:  # noqa
                _BUSQUEDA["anda"] = False
                if not _BUSQUEDA["aviso"]:
                    _BUSQUEDA["aviso"] = True
                    util.avisar("La búsqueda en Google de Gemini no anduvo", util.ocultar(str(e))[:900])
        ULTIMAS_FUENTES.clear()
        if not sin_busqueda_ok:
            raise RuntimeError("Búsqueda en Google no disponible")
        usuario += ("\n\n(IMPORTANTE: no pudiste buscar en Google. Respondé SOLO con lo que sabés con total seguridad "
                    "sobre hechos ya ocurridos y ampliamente conocidos; si no estás seguro, devolvé la lista vacía.)")
    return _gemini(sistema, usuario, temperatura, False)


def _gemini(sistema, usuario, temperatura=0.9, buscar=False):
    global _modelo_ok
    clave = util.secreto("GEMINI_API_KEY")
    if not clave:
        raise RuntimeError("Falta el secreto GEMINI_API_KEY (Settings → Secrets and variables → Actions)")
    preferidos = ([_modelo_ok] if _modelo_ok else []) + util.config().get("gemini_modelos", ["gemini-flash-latest"])
    probados, errores, descubiertos, bloqueos = set(), [], False, 0
    cola = list(preferidos)
    while cola or not descubiertos:
        if not cola:
            descubiertos = True
            cola = [m for m in _descubrir(clave) if m not in probados][:5]
            if cola:
                util.log("Busco modelos vigentes de Gemini:", ", ".join(cola))
            continue
        modelo = cola.pop(0)
        if modelo in probados:
            continue
        probados.add(modelo)
        texto, fin = "", ""
        # Si el modelo no acepta algún ajuste (pensamiento o filtros), pruebo sin él.
        for ajustes in ((True, True), (False, True), (False, False)):
            r = util.pedir("POST", API.format(modelo=modelo), headers={"x-goog-api-key": clave},
                           json=_cuerpo(sistema, usuario, temperatura, modelo, *ajustes, buscar=buscar),
                           intentos=1 if descubiertos else 3, espera=15, timeout=240)
            if r is not None and r.status_code == 400 and any(x in _mensaje(r).lower() for x in ("think", "safety")):
                continue
            break
        if r is None or r.status_code != 200:
            errores.append(f"{modelo}: {getattr(r, 'status_code', '?')} {_mensaje(r)}")
            continue
        datos = r.json()
        cand = (datos.get("candidates") or [{}])[0]
        en_pedido = (datos.get("promptFeedback") or {}).get("blockReason", "")
        fin = cand.get("finishReason", "") or en_pedido
        donde = "en lo que le mandamos" if en_pedido and not datos.get("candidates") else "en lo que la IA escribió"
        partes = (cand.get("content") or {}).get("parts", [])
        texto = "".join(p.get("text", "") for p in partes if not p.get("thought"))
        if buscar:
            meta = cand.get("groundingMetadata") or {}
            ULTIMAS_FUENTES[:] = [{"titulo": (c.get("web") or {}).get("title", ""), "url": (c.get("web") or {}).get("uri", "")}
                                  for c in meta.get("groundingChunks", []) if c.get("web")]
        try:
            resultado = _json_de(texto)
            if _modelo_ok != modelo:
                util.log("Modelo de Gemini usado:", modelo)
            _modelo_ok = modelo
            return resultado
        except Exception as e:  # noqa
            errores.append(f"{modelo}: respuesta sin JSON (motivo: {fin or 'desconocido'}) {str(e)[:80]}")
            if fin in BLOQUEOS:
                bloqueos += 1
                if bloqueos >= 2:  # dos modelos distintos lo rechazan: es el contenido del pedido
                    raise Bloqueado(f"Google bloqueó el pedido por su contenido ({fin}, {donde})")
    raise RuntimeError("Gemini falló con todos los modelos: " + " | ".join(errores))


def _limpiar(s, voz=False):
    s = str(s or "")
    # resultados: "2–1" o "2 - 1" se muestran "2 - 1" y se dicen "dos a uno" (antes quedaba "2,1")
    s = re.sub(r"(\d)\s*[–—-]\s*(\d)", r"\1 a \2" if voz else r"\1 - \2", s)
    s = s.replace("—", ", ").replace("–", ", ")
    s = re.sub(r"(\d)\s?%", r"\1 por ciento", s)
    s = EMOJI_RE.sub("", s)
    return re.sub(r"\s+", " ", s).replace(" ,", ",").strip()


_SIGLAS = ["FBI", "CIA", "NASA", "ONU", "AFA", "FIFA", "UNLP", "YPF", "DNI", "EEUU", "URSS", "ARA", "PFA", "SIDE"]
_SIGLAS_RE = re.compile(r"\b(" + "|".join(sorted(_SIGLAS, key=len, reverse=True)) + r")\b", re.IGNORECASE)
_SIGLAS_MAP = {s.lower(): s for s in _SIGLAS}


def _siglas(s, oracion=False):
    """Siglas siempre en mayúscula y, si es un título, mayúscula al principio."""
    s = _SIGLAS_RE.sub(lambda m: _SIGLAS_MAP.get(m.group(0).lower(), m.group(0)), s or "")
    if oracion:
        for i, c in enumerate(s):
            if c.isalpha():
                s = s[:i] + c.upper() + s[i + 1:]
                break
    return s


_EMOJI_REEMPLAZO = {"📅": "🗓️", "📆": "🗓️"}  # los calendarios muestran una fecha fija ("JULY 17") que confunde


def _emoji(e, defecto):
    e = str(e or "").strip()
    for viejo, nuevo in _EMOJI_REEMPLAZO.items():
        e = e.replace(viejo, nuevo)
    return e[:4] if e else defecto


def _broll(b):
    """Búsquedas en inglés para los videos de stock de la escena (una o dos)."""
    lista = b if isinstance(b, list) else [b]
    limpias = [re.sub(r"[^A-Za-z0-9 \-]", "", str(x or "")).strip()[:60] for x in lista]
    return [x for x in limpias if len(x) > 2][:2]


def _cartel(c):
    """Deja el cartel solo si está completo (si no, la escena va con foto o ilustración)."""
    if not isinstance(c, dict) or not c.get("tipo"):
        return None
    from . import carteles
    try:
        return c if carteles.valido(c) else None
    except Exception:  # noqa
        return None


def validar(d):
    cfg = util.config()
    escenas = []
    for e in d.get("escenas", []):
        voz = _limpiar(e.get("texto_voz") or e.get("texto"), voz=True)
        if voz:
            escenas.append({"texto_voz": voz,
                            "texto_pantalla": _siglas(_limpiar(e.get("texto_pantalla"))),
                            "emoji": _emoji(e.get("emoji"), "📜"),
                            "prompt": str(e.get("prompt") or "").strip(),
                            "foto": _limpiar(e.get("foto"))[:80],
                            "broll": _broll(e.get("broll")),
                            "cartel": _cartel(e.get("cartel")),
                            "destacar": _destacar(e.get("destacar"))})
    if escenas and not escenas[0]["texto_pantalla"]:
        escenas[0]["texto_pantalla"] = " ".join(escenas[0]["texto_voz"].split()[:6])
    carrusel = []
    for p in d.get("carrusel", []) or []:
        if p.get("titulo"):
            carrusel.append({"titulo": _siglas(_limpiar(p["titulo"]), True),
                             "cuerpo": _siglas(_limpiar(p.get("cuerpo") or p.get("texto")), True),
                             "emoji": _emoji(p.get("emoji"), "📜")})
    palabras = sum(len(e["texto_voz"].split()) for e in escenas)
    tope = int(cfg.get("palabras_max", 150))
    if len(escenas) < 4:
        raise ValueError(f"Guion corto: {len(escenas)} escenas")
    if palabras > tope + 15:  # un margen chico: el revisor después lo ajusta
        raise ValueError(f"Guion largo: {palabras} palabras (tope {tope})")
    tags = []
    for h in d.get("hashtags", []):
        h = "#" + re.sub(r"[^\wáéíóúñü]", "", str(h).lower().lstrip("#"))
        if len(h) > 2 and h not in tags:
            tags.append(h)
    for fijo in ("#futbol", "#futbolargentino"):
        if fijo not in tags:
            tags.append(fijo)
    mini = d.get("miniatura") or {}
    return {
        "titulo": _siglas(_limpiar(d.get("titulo")), True)[:95],
        "descripcion": _siglas(_limpiar(d.get("descripcion")), True),
        "hashtags": tags[:8],
        "miniatura": {"linea1": _siglas(_limpiar(mini.get("linea1") or d.get("titulo")), True),
                      "linea2": _siglas(_limpiar(mini.get("linea2"))),
                      "emoji": _emoji(mini.get("emoji"), escenas[0]["emoji"]),
                      "prompt": str(mini.get("prompt") or escenas[0]["prompt"]),
                      "foto": _limpiar(mini.get("foto"))[:80],
                      "dato": _limpiar(mini.get("dato"))[:22]},
        "veredicto": _veredicto(d.get("veredicto")),
        "fuentes": [_limpiar(x)[:120] for x in (d.get("fuentes") or []) if _limpiar(x)][:5],
        "escenas": escenas,
        "carrusel": carrusel[:10],
        "palabras": palabras,
    }


def _veredicto(v):
    v = _limpiar(v).upper().replace("Ó", "O")
    for opcion, texto in (("NUNCA", "NUNCA SE PROBÓ"), ("MEDIAS", "A MEDIAS"), ("MITO", "MITO"), ("VERDAD", "VERDAD")):
        if opcion in v:
            return texto
    return ""


class SinIdeas(RuntimeError):
    """Ninguna idea llegó al puntaje mínimo: mejor cambiar de serie que publicar algo flojo."""


def _material(fuentes, nivel):
    """Videos de referencia de YouTube (opcional, solo si hay YT_API_KEY y canales en la serie).
    nivel 0: todo el material; 1: solo los títulos; 2: sin material."""
    if nivel >= 2 or not fuentes:
        return ""
    bloques = []
    for i, f in enumerate(fuentes, 1):
        texto = f.get("transcripcion") or f.get("descripcion") or ""
        cab = (f'VIDEO DE REFERENCIA {i} · "{f["titulo"]}" · canal {f["canal"]} · {f.get("vistas", "?")} vistas, '
               f'{f.get("score", "?")} veces su promedio')
        bloques.append(cab + ("\n" + texto[:3000] if nivel == 0 and texto else ""))
    return "\n\n".join(bloques)


def _protagonistas_recientes(titulos_previos, cuantos=40):
    """Apellidos de los protagonistas de los últimos videos (vienen como '… [protagonista: Nombre]')."""
    out = set()
    for t in titulos_previos[:cuantos]:
        m = re.search(r"\[protagonista: ([^\]]+)\]", t)
        if m:
            pal = [w for w in re.findall(r"[a-záéíóúñü]+", m.group(1).lower()) if len(w) >= 4]
            if pal:
                out.add(pal[-1])
    return out


def _repite_protagonista(c, recientes):
    texto = " ".join(str(c.get(k) or "") for k in ("tema", "gancho")) + " " + " ".join(c.get("wikipedia") or [])
    pal = set(re.findall(r"[a-záéíóúñü]+", texto.lower()))
    return bool(recientes & pal)


def _destacar(v):
    """Palabra o cifra corta para mostrar en grande en esa escena (máx. 18 caracteres)."""
    v = _limpiar(v)
    return v[:18] if 2 <= len(v) <= 18 else ""


def _previos(titulos_previos):
    return "\n".join("- " + t for t in titulos_previos[:60]) or "- (ninguno todavía)"


def _material_de_la_serie(serie, tema=None):
    """Datos frescos que necesita la serie antes de elegir el tema (actualidad y efemérides)."""
    from . import datos_futbol, wiki
    fuente = serie.get("fuente", "wiki")
    if fuente == "actualidad":
        modo = "previa" if "PREVIA" in serie["prompt"] else "finde"
        try:
            datos = datos_futbol.resumen(modo)
        except datos_futbol.SinDatos as e:
            raise SinIdeas(f"No hay datos de football-data: {e}")
        otras, fuentes_web = datos_futbol.buscar_otras_ligas(modo)
        return (datos + ("\n\n" + otras if otras else "")), fuentes_web
    if fuente in ("pantalla", "pantalla_archivo"):
        # 1) lo que pegaste vos en el buzón (data/notas.md) va primero
        from . import notas
        NOTA_ELEGIDA.clear()
        RESERVA_ELEGIDA.clear()
        b = notas.buzon()
        if b:
            url, comentario, texto = b
            NOTA_ELEGIDA.append(url)
            util.log("Uso una nota del buzón:", url)
            return ("NOTA DEL BUZÓN (elegida a mano" + (f': "{comentario}"' if comentario else "") + "):\n" + texto), \
                [{"titulo": "nota del buzón", "url": url}]
    if fuente == "pantalla_archivo":
        from . import notas, producciones
        PRODUCCION_ELEGIDA.clear()
        # 2) la reserva de anécdotas con sus notas (data/anecdotas.json)
        res = notas.reserva()
        if res:
            prod, lista = res
            textos, fuentes = [], []
            for a in lista[:3]:
                if a.get("fuente_url") and len(textos) < 2:
                    t = notas.texto_de(a["fuente_url"], maximo=5000)
                    if t:
                        textos.append(t)
                if a.get("fuente_url"):
                    fuentes.append({"titulo": a.get("fuente_medio", "nota"), "url": a["fuente_url"]})
            RESERVA_ELEGIDA[:] = [a.get("id") for a in lista]
            util.log("Uso la reserva de anécdotas:", prod, f"({len(lista)} sin usar)")
            return (f"ANÉCDOTAS DE LA RESERVA SOBRE {prod.upper()} (cada una con su id):\n" +
                    "\n".join(f'- [id {a.get("id")}] {a["anecdota"]}' + (f' (fuente: {a.get("fuente_medio", "")})'
                                                                       if a.get("fuente_medio") else "") for a in lista[:8]) +
                    ("\n\nTEXTO DE LAS NOTAS:\n" + "\n\n".join(textos) if textos else "")), fuentes
        probadas = []
        for _ in range(3):
            prod = producciones.elegir()
            if not prod:
                break
            probadas.append(prod["titulo"])
            nombre = f'{prod["titulo"]} ({prod.get("plataforma", "?")}, {prod.get("anio", "?")})'
            try:
                r = gemini("Sos un periodista de espectáculos y deportes argentino, muy riguroso. Nunca inventás datos.",
                           f"Buscá en Google notas de diarios y portales sobre {nombre}, sobre {prod.get('protagonista', '')}. "
                           "Quiero las anécdotas, historias y datos curiosos que cuenta esa producción y que los medios "
                           "replicaron (las que más pegaron), y qué dicen los medios sobre si pasaron de verdad. Solo lo que "
                           'aparezca en las notas. Respondé solo JSON: {"anecdotas": [{"anecdota": "...", "que_dicen": "..."}]}',
                           temperatura=0.3, buscar=True, sin_busqueda_ok=True)
                items = [x for x in r.get("anecdotas", []) if isinstance(x, dict) and x.get("anecdota")][:10]
            except Exception as e:  # noqa
                util.log("La búsqueda sobre", nombre, "falló:", util.ocultar(e))
                items = []
            if items:
                PRODUCCION_ELEGIDA.append(prod["titulo"])
                return (f"ANÉCDOTAS DE {nombre.upper()} QUE REPLICARON LOS MEDIOS:\n" +
                        "\n".join(f'- {x["anecdota"]}' + (f' · Qué dicen los medios: {x["que_dicen"]}'
                                                          if x.get("que_dicen") else "") for x in items)), \
                    list(ULTIMAS_FUENTES)
            producciones.sumar_uso(prod["titulo"])  # sin anécdotas: que no la vuelva a elegir enseguida
        # 4) sin búsqueda: los artículos de Wikipedia de la producción y de su protagonista
        from . import wiki
        for _ in range(3):
            prod = producciones.elegir()
            if not prod:
                break
            articulos = wiki.material([x for x in (prod.get("wikipedia") or prod["titulo"], prod.get("protagonista")) if x],
                                      maximo_total=10000)
            if articulos:
                PRODUCCION_ELEGIDA.append(prod["titulo"])
                util.log("Uso Wikipedia para", prod["titulo"])
                return (f'PRODUCCIÓN: {prod["titulo"]} ({prod.get("plataforma", "?")}, {prod.get("anio", "?")}). Contá una '
                        "anécdota o dato curioso que aparezca en estos artículos y que esté relacionado con lo que cuenta "
                        "la producción o con su protagonista:\n\n" + wiki.como_texto(articulos)), \
                    [{"titulo": "Wikipedia: " + a["titulo"], "url": a["url"]} for a in articulos]
            producciones.sumar_uso(prod["titulo"])
            probadas.append(prod["titulo"])
        if not probadas:
            raise SinIdeas("El catálogo de series y películas está vacío (no se pudo armar)")
        raise SinIdeas("No encontré anécdotas en: " + "; ".join(probadas))
    if fuente == "pantalla":
        # series, películas y documentales de fútbol que están dando que hablar (Gemini busca en Google)
        hoy = util.ahora().date()
        try:
            r = gemini("Sos un periodista de espectáculos y deportes argentino, muy riguroso. Nunca inventás datos.",
                       f"Hoy es {hoy:%d/%m/%Y}. Buscá en Google notas de las últimas tres semanas sobre series, películas o "
                       "documentales de fútbol (Netflix, Prime Video, Disney+, Max, Star+, YouTube, cine) que estén dando "
                       "que hablar en Argentina, y las anécdotas, historias o datos curiosos de esas producciones que los "
                       "diarios y portales están replicando. Para cada anécdota: la producción, la plataforma, qué cuenta y "
                       "qué dicen los medios sobre si pasó de verdad. Solo lo que aparezca en las notas. Respondé solo JSON: "
                       '{"anecdotas": [{"produccion": "...", "plataforma": "...", "anecdota": "...", "que_dicen": "..."}]}',
                       temperatura=0.3, buscar=True)
            items = [x for x in r.get("anecdotas", []) if isinstance(x, dict) and x.get("anecdota")][:12]
            if items:
                return ("ANÉCDOTAS DE SERIES Y PELÍCULAS DE FÚTBOL QUE ESTÁN DANDO QUE HABLAR (notas de estas semanas):\n" +
                        "\n".join(f'- [{x.get("produccion", "?")}, {x.get("plataforma", "?")}] {x["anecdota"]}'
                                  + (f' · Qué dicen los medios: {x["que_dicen"]}' if x.get("que_dicen") else "")
                                  for x in items)), list(ULTIMAS_FUENTES)
        except Exception as e:  # noqa
            util.log("La búsqueda de series y películas falló:", util.ocultar(e))
        raise SinIdeas("No encontré anécdotas frescas de series o películas de fútbol en las noticias")
    if fuente == "especial" and tema:
        # pedido puntual: lo que dicen las noticias de estos días sobre ese tema (Gemini busca en Google)
        hoy = util.ahora().date()
        try:
            r = gemini("Sos un periodista deportivo argentino muy riguroso. Nunca inventás datos.",
                       f'Buscá en Google noticias de los últimos días (hoy es {hoy:%d/%m/%Y}) relacionadas con: "{tema}". '
                       "Contexto actual (partido que se viene, rival, fecha, estadio, cómo llegan, datos históricos que "
                       "estén citando los medios). Solo datos que aparezcan en las noticias. Respondé solo JSON: "
                       '{"datos": ["..."]}', temperatura=0.3, buscar=True)
            datos = [x for x in r.get("datos", []) if isinstance(x, str) and x.strip()][:15]
            if datos:
                return "CONTEXTO ACTUAL (noticias de estos días):\n" + "\n".join("- " + x for x in datos), \
                    list(ULTIMAS_FUENTES)
        except Exception as e:  # noqa
            util.log("La búsqueda del contexto actual falló:", util.ocultar(e))
        return "", []
    if fuente == "efemeride":
        hoy = util.ahora().date()
        lineas = wiki.efemerides(hoy)
        if not lineas:
            raise SinIdeas("Wikipedia no tiene efemérides futboleras para hoy")
        return (f"QUÉ PASÓ UN DÍA COMO HOY ({hoy.day} de {wiki.MESES[hoy.month - 1]}), según Wikipedia "
                f"(año actual: {hoy.year}):\n" + "\n".join(lineas)), []
    return "", []


RESUMEN_FINDE = (
    "FORMATO DE HOY: RESUMEN DEL FINDE (no una sola noticia). Con los DATOS DEL FINDE armá un repaso ágil:\n"
    "1. Gancho con LO MÁS FUERTE del finde (un batacazo de verdad, un argentino que la rompió, un campeón o una racha "
    "histórica). Si no hubo nada así, arrancá con la pelea más picante por el título.\n"
    "2. Repaso rápido de las ligas grandes (Premier, LaLiga, Serie A, Bundesliga, Ligue 1 y, si hay datos, Brasileirão): "
    "una frase por liga con el puntero y el dato clave (cómo le fue, cuántos puntos de ventaja, quién se le acerca).\n"
    "3. Los argentinos destacados del finde, si los hay (goles, asistencias, figuras).\n"
    "4. Cierre con una pregunta para comentar (\"¿Quién sale campeón en la Premier?\").\n"
    "- Un resultado común se nombra de pasada dentro del repaso, nunca como la noticia principal.\n"
    "- Cada número tiene que estar en los datos. Resultados escritos como 2-1 en pantalla y dichos \"dos a uno\".\n"
    "- Una o dos escenas por liga, con foto del jugador o del estadio protagonista. Título tipo \"Así quedó el finde\" o "
    "con lo más fuerte (máximo 40 caracteres). miniatura.dato: la fecha del finde o el resultado del batacazo.")


def _es_resumen(serie):
    return (serie.get("fuente") == "actualidad" and "PREVIA" not in serie.get("prompt", "")
            and util.config().get("actualidad_resumen", True))


def _aprendizajes(serie):
    """Lo que aprendió el último reporte semanal (qué anduvo, qué no, ideas): se usa como guía, no como dato."""
    a = util.leer_json("data/aprendizajes.json", {})
    if not a or not util.config().get("usar_aprendizajes", True):
        return ""
    ideas = [f'{x.get("titulo", "")}' for x in a.get("ideas", []) if serie["nombre"].lower() in str(x.get("serie", "")).lower()]
    partes = [f'APRENDIZAJES DEL ÚLTIMO REPORTE ({a.get("fecha", "")}). Usalos como guía para elegir y puntuar, nunca como '
              "fuente de datos (los hechos salen del material):"]
    if a.get("mejores"):
        partes.append("- Lo que MEJOR nos anduvo: " + "; ".join(a["mejores"]))
    if a.get("peores"):
        partes.append("- Lo que PEOR nos anduvo (evitá ideas parecidas): " + "; ".join(a["peores"]))
    for nombre, clave in (("Patrones que rinden", "patrones"), ("Estructuras que funcionan", "estructuras"),
                          ("Reforzar", "reforzar")):
        if a.get(clave):
            partes.append(f"- {nombre}: " + "; ".join(str(x) for x in a[clave]))
    for x in a.get("cambiar", []):
        if serie["nombre"].lower() in str(x.get("serie", "")).lower():
            partes.append(f'- Para esta serie: {x.get("por_que", "")} → {x.get("propuesta", "")}')
    if ideas:
        partes.append("- Ideas sugeridas para esta serie (podés tomarlas si tienen respaldo): " + "; ".join(ideas))
    return "\n".join(partes) if len(partes) > 1 else ""


def elegir_tema(serie, titulos_previos, tema=None, material_yt=""):
    """La IA propone candidatas, se puntúan y se queda con la mejor que tenga respaldo.
    Si ninguna llega al puntaje mínimo, levanta SinIdeas (la fábrica cambia de serie y avisa)."""
    from . import wiki
    cfg = util.config()
    minimo = float(cfg.get("puntaje_minimo", 7))
    fuente = serie.get("fuente", "wiki")
    datos, fuentes_web = _material_de_la_serie(serie, tema)
    solo_datos = bool(datos) and fuente in ("actualidad", "efemeride", "pantalla", "pantalla_archivo")  # las ideas tienen que salir de esos datos
    tend = ""
    if cfg.get("usar_tendencias", True):
        try:
            from . import tendencias
            tend = tendencias.hoy(cfg)
        except Exception as e:  # noqa
            util.log("No pude leer las tendencias:", util.ocultar(e))
    if tend:
        datos = (datos + "\n\n" if datos else "") + "TENDENCIAS DE HOY:\n" + tend
    apr = _aprendizajes(serie)
    if apr:
        datos = (datos + "\n\n" if datos else "") + apr
    if _es_resumen(serie) and not tema:
        if not solo_datos:
            raise SinIdeas("No hay datos del finde para el resumen")
        return ({"tema": "Resumen del fin de semana en las principales ligas", "gancho": "", "puntaje": 10},
                [], datos, fuentes_web)
    if tema:
        pedido = f'Tema pedido: "{tema}".\n' + serie["prompt"] + "\n\nDevolvé UNA candidata sobre ese tema exacto. "
    else:
        pedido = (serie["prompt"] + "\n\nTemas ya publicados (NO repetir ni hacer variantes muy parecidas):\n" +
                  _previos(titulos_previos) + "\n\n" + ((datos[:14000] + "\n\n") if datos else "") +
                  "Proponé 5 candidatas distintas" + (" usando SOLO los datos de arriba" if solo_datos else "") +
                  ", ordenadas de la que más puede explotar en redes a la que menos. ")
    if fuente == "actualidad":
        pedido += ("CRITERIO DE RELEVANCIA (exigente): un resultado normal NO alcanza, aunque sea contra un grande "
                   "(que un equipo de arriba le gane a otro de arriba, o un 2 a 1 cualquiera, vale 5 o menos). Vale 8 o más "
                   "solo si es un batacazo de verdad (un equipo de la zona baja le gana a uno de los primeros), un "
                   "argentino que hizo algo enorme (doblete o más, récord, gol decisivo, título), un campeón definido, "
                   "una racha histórica o algo que todo el mundo futbolero está comentando. ")
    pedido += ('Para cada una: "tema" (una frase con quién, qué y cuándo), "gancho" (la primera frase del video), '
               '"wikipedia" (de 1 a 3 títulos de artículos de Wikipedia en español que cuenten esos hechos; el título exacto '
               'si lo sabés) y "puntaje" (de 1 a 10, siendo exigente: 9-10 solo si un futbolero argentino lo mandaría a '
               'sus amigos al toque; bajá puntos si la historia ya la sabe todo el mundo, si es información seca o si no estás '
               'seguro de los hechos; lo que mejor anda en la cuenta: protagonistas que conoce todo el mundo (Messi, Maradona, '
               'Riquelme, Ronaldo, Ronaldinho, Pelé, la Selección) o clubes argentinos con hinchada grande (Boca, River, '
               'Racing, Independiente, San Lorenzo, Estudiantes, Gimnasia, Newell\'s, Rosario Central, Vélez, Huracán, '
               'Quilmes) con un dato que casi nadie sabe, y lo que toca el orgullo de hincha; si el protagonista es un '
               'jugador extranjero poco conocido o un tema de nicho, que no pase de 6; '
               'sumá hasta 2 puntos si se conecta de verdad con algo que es TENDENCIA HOY, sin forzarlo) y "conexion" '
               '(cómo se engancha con la actualidad: el club juega hoy, el jugador es noticia, se cumple un aniversario, '
               'se habla de un pase parecido; vacío si no hay una conexión real). '
               'Respondé solo JSON: {"candidatas": [{"tema": "...", "gancho": "...", "wikipedia": ["..."], "puntaje": 8, '
               '"conexion": "...", "id": "id de la anécdota de la reserva si usaste una, o vacío"}]}')
    try:
        candidatas = [c for c in gemini(_prompt("maestro.md"), pedido, temperatura=1.0).get("candidatas", [])
                      if isinstance(c, dict) and c.get("tema")]
    except Exception as e:  # noqa
        util.log("No pude elegir el tema:", util.ocultar(e))
        candidatas = []
    if tema and not candidatas:
        candidatas = [{"tema": tema, "gancho": "", "wikipedia": [tema], "puntaje": 10}]

    def puntos(c):
        try:
            return float(c.get("puntaje", 0))
        except (TypeError, ValueError):
            return 0.0
    candidatas.sort(key=puntos, reverse=True)
    util.log("Candidatas:", " | ".join(f'{c["tema"][:60]} ({puntos(c):g})' for c in candidatas))
    recientes = _protagonistas_recientes(titulos_previos)
    for c in candidatas[:5]:
        if puntos(c) < minimo and not tema:
            break
        if not tema and _repite_protagonista(c, recientes):
            util.log("Protagonista ya contado hace poco, descarto:", c["tema"])
            continue
        consultas = [x for x in (c.get("wikipedia") or []) if x][:3] + ([tema] if tema else [])
        articulos = wiki.material(consultas, maximo_total=9000)
        if articulos or (fuente in ("actualidad", "pantalla") and solo_datos) or \
                (fuente == "pantalla_archivo" and solo_datos and fuentes_web) or (fuente == "especial" and datos):
            util.log("Tema elegido:", c["tema"], f"({puntos(c):g})",
                     "· respaldo:", ", ".join(a["titulo"] for a in articulos) or "datos de la semana")
            return c, articulos, datos, fuentes_web
        util.log("Sin respaldo, descarto:", c["tema"])
    mejor = f'{candidatas[0]["tema"]} ({puntos(candidatas[0]):g})' if candidatas else "ninguna"
    raise SinIdeas(f'La serie "{serie["nombre"]}" no tuvo ninguna idea con puntaje {minimo:g} o más y respaldo. '
                   f"La mejor fue: {mejor}.")


def _pedido(serie, titulos_previos, candidata, material):
    elegido = ""
    if candidata:
        elegido = (f'HISTORIA ELEGIDA: {candidata.get("tema", "")}\n'
                   f'Idea de gancho (mejorala si podés): {candidata.get("gancho", "")}\n'
                   + (f'CONEXIÓN CON LA ACTUALIDAD (usala en el gancho o en el cierre, sin forzarla y solo con datos que '
                      f'estén en el material): {candidata["conexion"]}\n' if candidata.get("conexion") else "") + "\n")
    material = material or ("(No hay material de referencia: usá solo hechos archiconocidos y seguros. "
                            "Ante la duda, contalo sin el dato.)")
    extra = (RESUMEN_FINDE + "\n\n") if _es_resumen(serie) else ""
    return (serie["prompt"] + "\n\n" + extra + elegido + _prompt("formato.md") + "\n\n"
            "Temas ya publicados (NO repetir):\n" + _previos(titulos_previos) + "\n\n"
            "MATERIAL DE REFERENCIA (los hechos, nombres y números del guion tienen que salir de acá; el texto tiene que ser "
            "nuestro, nunca copiado ni traducido frase por frase):\n\n" + material[:16000])


_SISTEMA_MINIMO = ("Sos un narrador futbolero argentino que cuenta historias reales del fútbol en videos cortos. "
                   "Escribís en español rioplatense, con voseo, claro y con picardía. Nunca inventás datos.")


def _acortar_titulo(contenido, sistema):
    tope = int(util.config().get("titulo_max", 40))
    if len(contenido["titulo"]) <= tope:
        return contenido
    try:
        r = gemini(sistema, f'Este título de video tiene {len(contenido["titulo"])} caracteres y el máximo es {tope}: '
                            f'"{contenido["titulo"]}". Historia: {contenido["escenas"][0]["texto_voz"]} '
                            f'Escribí 3 títulos alternativos cortos y picantes de máximo {tope} caracteres '
                            '(contando espacios), sin emojis, en español rioplatense. Respondé solo JSON: '
                            '{"titulos": ["...", "...", "..."]}', temperatura=0.8)
        for t in r.get("titulos", []):
            t = _siglas(_limpiar(t), True)
            if 8 <= len(t) <= tope:
                util.log("Título acortado:", contenido["titulo"], "→", t)
                contenido["titulo"] = t
                return contenido
    except Exception as e:  # noqa
        util.log("No pude acortar el título:", util.ocultar(e))
    corto = contenido["miniatura"]["linea1"]
    if len(corto) <= tope:
        contenido["titulo"] = corto
    return contenido


def escribir(serie, fuentes, titulos_previos, tema=None):
    from . import wiki
    sistema = _prompt("maestro.md")
    candidata, articulos, datos, fuentes_web = elegir_tema(serie, titulos_previos, tema, _material(fuentes, 1))
    material = "\n\n".join(x for x in (datos, wiki.como_texto(articulos)) if x)
    borrador = None
    for sis, mat in ((sistema, material), (sistema, material[:6000]), (_SISTEMA_MINIMO, material[:6000])):
        try:
            borrador = validar(gemini(sis, _pedido(serie, titulos_previos, candidata, mat)))
            break
        except Bloqueado as e:
            util.avisar("Google bloqueó el pedido, reintento", str(e))
        except ValueError as e:
            util.log("Borrador inválido, reintento:", e)
    if borrador is None:
        raise RuntimeError("No se pudo escribir el guion después de 3 intentos")
    util.log("Borrador:", borrador["titulo"], f'({borrador["palabras"]} palabras)')
    final = borrador
    try:
        para_revisar = {k: v for k, v in borrador.items() if k not in ("palabras", "carrusel")}
        chequeo = ("\n\nMATERIAL DE REFERENCIA (para chequear cada dato):\n" + material[:16000]) if material else \
            "\n\n(No hubo material de referencia: sacá todo dato que no sea archiconocido y seguro.)"
        revisado = gemini(sistema, _prompt("revision.md") + "\n\nJSON A REVISAR:\n" +
                          json.dumps(para_revisar, ensure_ascii=False) + chequeo, temperatura=0.6)
        final = validar(revisado)
        util.log("Revisado:", final["titulo"], f'({final["palabras"]} palabras)')
    except Exception as e:  # noqa
        util.log("La revisión falló, uso el borrador:", util.ocultar(e))
    final = _acortar_titulo(final, sistema)
    final["wikipedia"] = [{"titulo": a["titulo"], "url": a["url"], "idioma": a["idioma"]} for a in articulos]
    final["web"] = fuentes_web[:5]
    final["datos_futbol"] = bool(datos) and serie.get("fuente") == "actualidad"
    final["tema"] = (candidata or {}).get("tema", "")
    final["puntaje"] = (candidata or {}).get("puntaje")
    if serie.get("fuente") == "pantalla_archivo" and PRODUCCION_ELEGIDA:
        from . import producciones
        producciones.sumar_uso(PRODUCCION_ELEGIDA[0])
    if NOTA_ELEGIDA or RESERVA_ELEGIDA:
        from . import notas
        for url in NOTA_ELEGIDA:
            notas.marcar_usada(url)
        elegido = str((candidata or {}).get("id") or "").strip()
        if RESERVA_ELEGIDA:
            notas.marcar_usada(elegido if elegido in RESERVA_ELEGIDA else RESERVA_ELEGIDA[0])
        NOTA_ELEGIDA.clear()
        RESERVA_ELEGIDA.clear()
    return final
