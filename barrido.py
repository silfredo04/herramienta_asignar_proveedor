"""
barrido.py -- Barrido de asignacion de proveedor (sweep) sobre ST_DET.

Poblaciones:
  A  lineas con PROVED y PROV_DESP ambos NULL en servicios EST='A'
     -> asignacion REAL.  Se procesa con el bloque PL/SQL (variante segura).
  B  lineas con PROVED puesto y PROV_DESP NULL en servicios EST='A'
     -> NO es un proveedor faltante: el PROVED ya es valido.  Solo se completa
        PROV_DESP = PROVED.  Nunca se usa el bloque aqui.
  C  servicios EST='C' (cerrados) -> historico, requiere decision de negocio.

Uso:
  python barrido.py --pais JA --poblacion A                    # simulacion
  python barrido.py --pais JA --poblacion A --ejecutar
  python barrido.py --pais JA --poblacion B --ejecutar
  python barrido.py --pais JA --poblacion A --no-tocar-mas-dias 7 --ejecutar
  python barrido.py --revertir --snapshot <archivo.json>
"""
import argparse
import datetime
import json
import os
import subprocess
import sys
import time

import oracledb

oracledb.init_oracle_client(lib_dir=r"C:\instantclient_21_3")

BASE = os.path.dirname(os.path.abspath(__file__))
SECRETS = {
    ("JA", "prd"): "JAMAR_DB_SEUS_DATABASE_PRD",
    ("JA", "dev"): "JAMAR_DB_SEUS_DATABASE_DEV",
    ("JP", "prd"): "JAMAR_DB_SEUS_DATABASE_PRD_JP",
    ("JP", "dev"): "JAMAR_DB_SEUS_DATABASE_DEV_JP",
}
MARCA = {"JA": "TORONTO", "JP": "KANDY"}
SQL_SEGURO = os.path.join(BASE, "asignar_proveedor_seguro.sql")
SNAP_DIR = os.path.join(os.path.dirname(BASE), "snapshots")


def get_secret(name, region="us-east-1"):
    out = subprocess.run(["aws", "secretsmanager", "get-secret-value", "--secret-id", name,
                          "--region", region], capture_output=True, text=True, check=True)
    payload = json.loads(out.stdout)
    blob = payload.get("SecretString")
    if blob is None:
        import base64
        blob = base64.b64decode(payload["SecretBinary"]).decode()
    return json.loads(blob)


def connect(pais, ambiente="prd"):
    cr = get_secret(SECRETS[(pais, ambiente)])
    dsn = oracledb.makedsn(cr["host"], int(cr["port"]), sid=cr["dbname"])
    con = oracledb.connect(user=cr["username"], password=cr["password"], dsn=dsn)
    con.nls_timestamp_format = "YYYY-MM-DD HH24:MI:SS"
    return con


def q(con, sql, **kw):
    cur = con.cursor()
    try:
        cur.execute(sql, kw or {})
        return cur.fetchall()
    finally:
        cur.close()


def _split_put_line(text):
    out, i = [], 0
    token = "DBMS_OUTPUT.PUT_LINE"
    while True:
        j = text.find(token, i)
        if j < 0:
            out.append(text[i:])
            break
        out.append(text[i:j])
        k = j + len(token)
        while k < len(text) and text[k] in " \t\r\n":
            k += 1
        if k >= len(text) or text[k] != "(":
            out.append(text[j:k])
            i = k
            continue
        depth, start, in_str = 0, k, False
        while k < len(text):
            ch = text[k]
            if in_str:
                if ch == "'":
                    if k + 1 < len(text) and text[k + 1] == "'":
                        k += 2
                        continue
                    in_str = False
            else:
                if ch == "'":
                    in_str = True
                elif ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        k += 1
                        break
            k += 1
        expr = text[start + 1:k - 1]
        while k < len(text) and text[k] in " \t\r\n":
            k += 1
        if k < len(text) and text[k] == ";":
            k += 1
        out.append(f"l_log := l_log || ({expr}) || CHR(10);")
        i = k
    return "".join(out)


def build_runner(ser, sql_file=SQL_SEGURO):
    with open(sql_file, encoding="utf-8") as f:
        block = f.read()
    lines = [l for l in block.splitlines() if not l.strip().startswith("--")]
    block = "\n".join(lines).replace("&Ser", str(ser)).strip()
    if block.endswith("/"):
        block = block[:-1].strip()
    block = _split_put_line(block)
    return """
DECLARE
  l_log CLOB := TO_CLOB('');
  l_err VARCHAR2(4000);
BEGIN
  BEGIN
    {inner}
  EXCEPTION
    WHEN OTHERS THEN
      l_err := SQLERRM;
  END;
  l_log := l_log || NVL(l_err, '');
  :out_msg := l_log;
END;
""".format(inner=block)


# --------------------------------------------------------------------------- #
def _in_list(items):
    return ",".join(":i%d" % i for i in range(len(items)))


def _q_chunk(con, pais, cods, sql_tpl):
    """Ejecuta una consulta con IN(...) troceada en bloques de 900 (limite ORA-01795)."""
    out = []
    for i in range(0, len(cods), 900):
        lote = cods[i:i + 900]
        binds = {f"i{j}": c for j, c in enumerate(lote)}
        out.extend(q(con, sql_tpl.format(inl=_in_list(lote)), e=pais, **binds))
    return out


def universo(con, pais, poblacion, no_tocar_mas_dias=0, est="A"):
    """Lineas del universo (poblacion 'A' o 'B').

    Diseño (optimizado para BD grandes): la consulta base NO lleva subconsultas
    correlacionadas; el detalle por COD se resuelve con lookups por lista
    (indices C_EMP,COD) y el mapa marca->proveedor se calcula una sola vez.
    """
    cond = []
    if poblacion == "A":
        cond.append("d.PROVED IS NULL AND d.PROV_DESP IS NULL")
    elif poblacion == "B":
        cond.append("d.PROVED IS NOT NULL AND d.PROV_DESP IS NULL")
    if no_tocar_mas_dias:
        cond.append(f"(d.FEC_MOD IS NULL OR d.FEC_MOD < TRUNC(SYSDATE) - {int(no_tocar_mas_dias)})")
    where = " AND ".join(cond)

    # 1) lineas del universo (liviano)
    sql_base = f"""
        SELECT d.SER, d.CSC, d.COD, d.PROVED, d.PROV_DESP, d.AGE,
               TO_CHAR(d.FEC_MOD,'YYYY-MM-DD') fec_mod
          FROM JAMAR.ST_DET d JOIN JAMAR.ST_ENC e
            ON e.SER=d.SER AND e.C_EMP=d.C_EMP AND e.AGE=d.AGE
         WHERE e.C_EMP=:e AND e.EST=:est AND {where}
         ORDER BY d.SER, d.CSC
    """
    base = q(con, sql_base, e=pais, est=est)
    if not base:
        return []

    cods = sorted({r[2] for r in base if r[2]})

    # 2) catalogo de articulos (lookup por lista -> usa ARTICULO_KEY)
    art = {}
    if cods:
        for cod, marca, nom in _q_chunk(con, pais, cods, """SELECT COD, TRIM(MARCA_PROD), SUBSTR(NOM,1,38)
                                        FROM JAMAR.ARTICULO
                                       WHERE C_EMP=:e AND COD IN ({inl})"""):
            art[cod] = (marca, nom)

    # 3) PROV_ART de esos codigos (lookup por lista -> usa PROV_ART_COD1)
    pa = {}
    if cods:
        for cod, n_ide, fec_act in _q_chunk(con, pais, cods, """SELECT COD, N_IDE, FEC_ACT FROM JAMAR.PROV_ART
                                            WHERE C_EMP=:e AND COD IN ({inl})"""):
            pa.setdefault(cod, []).append((n_ide, fec_act))

    # 4) mapa marca -> proveedor mas reciente (una sola vez)
    marcas = sorted({art[c][0] for c in cods if c in art and art[c][0]})
    if MARCA[pais] not in marcas:
        marcas.append(MARCA[pais])
    mapa_marca = {}
    if marcas:
        for marca, nide in _q_chunk(con, pais, marcas, """
                SELECT TRIM(i.MARCA_PROD), MIN(p.N_IDE) KEEP (DENSE_RANK LAST ORDER BY p.FEC_ACT)
                  FROM JAMAR.ARTICULO i JOIN JAMAR.PROV_ART p
                    ON p.C_EMP=i.C_EMP AND p.COD=i.COD
                 WHERE i.C_EMP=:e AND TRIM(i.MARCA_PROD) IN ({inl})
                 GROUP BY TRIM(i.MARCA_PROD)"""):
            mapa_marca[marca] = nide
    nide_c = mapa_marca.get(MARCA[pais])

    # 5) armar los registros
    out = []
    for ser, csc, cod, proved, prov_desp, age, fec_mod in base:
        marca, nom = art.get(cod, (None, None))
        filas_pa = pa.get(cod, [])
        nide_a = min((x[0] for x in filas_pa), default=None)
        nide_b = mapa_marca.get(marca) if marca else None
        proved_valido = 1 if any(x[0] == proved for x in filas_pa) else 0
        out.append(dict(SER=ser, CSC=csc, COD=cod, PROVED=proved, PROV_DESP=prov_desp,
                        AGE=age, FEC_MOD=fec_mod, MARCA=marca, DESCR=nom,
                        N_PROV_ART=len(filas_pa), NIDE_A=nide_a, NIDE_B=nide_b,
                        NIDE_C=nide_c, PROVED_VALIDO=proved_valido))
    return out


def reporte(con, pais, filas, poblacion):
    print("=" * 110)
    print(f"  UNIVERSO - poblacion {poblacion}   [empresa {pais}]")
    print("=" * 110)
    if not filas:
        print("  (vacio - no hay nada que hacer)")
        print()
        return
    servicios = sorted({f["SER"] for f in filas})
    cods = sorted({f["COD"] for f in filas})
    print(f"  lineas={len(filas)}   servicios={len(servicios)}   codigos_distintos={len(cods)}")
    ant = {}
    hoy = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    d30 = (datetime.date.today() - datetime.timedelta(days=30)).isoformat()
    d180 = (datetime.date.today() - datetime.timedelta(days=180)).isoformat()
    for f in filas:
        if not f["FEC_MOD"]:
            k = "sin FEC_MOD"
        elif f["FEC_MOD"] >= hoy:
            k = "hoy/ayer"
        elif f["FEC_MOD"] >= d30:
            k = "7-30d"
        elif f["FEC_MOD"] >= d180:
            k = "30-180d"
        else:
            k = ">180d"
        ant[k] = ant.get(k, 0) + 1
    print("  antiguedad (FEC_MOD): " + "  ".join(f"{k}={v}" for k, v in sorted(ant.items())))
    if poblacion == "A":
        r = {"a": 0, "b": 0, "c": 0, "x": 0, "nuevo": 0}
        for f in filas:
            nprov = f["N_PROV_ART"]
            if f["NIDE_A"] is not None:
                r["a"] += 1
            elif f["NIDE_B"] is not None:
                r["b"] += 1
            elif f["NIDE_C"] is not None:
                r["c"] += 1
            else:
                r["x"] += 1
            if nprov == 0:
                r["nuevo"] += 1
        print(f"  ruta prevista: rama a={r['a']}  b={r['b']}  c={r['c']}  sin_proveedor={r['x']}")
        print(f"  PROV_ART nuevos a crear: {r['nuevo']}")
    else:
        val = sum(1 for f in filas if f["PROVED_VALIDO"])
        print(f"  PROVED ya valido en PROV_ART: {val} / {len(filas)}   "
              f"(incoherentes: {len(filas) - val})")
        print("  ACCION: UPDATE ST_DET SET PROV_DESP = PROVED  (no se toca PROVED, no se crea PROV_ART)")
    print()


def snapshot(con, pais, filas, poblacion):
    os.makedirs(SNAP_DIR, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    path = os.path.join(SNAP_DIR, f"snap_{pais}_{poblacion}_{stamp}.json")
    data = {
        "pais": pais, "poblacion": poblacion,
        "creado": datetime.datetime.now().isoformat(),
        "lineas": [{"SER": f["SER"], "CSC": f["CSC"], "AGE": f["AGE"], "COD": f["COD"],
                    "PROVED": f["PROVED"], "PROV_DESP": f["PROV_DESP"]}
                   for f in filas],
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    print(f"  snapshot guardado: {path}  ({len(filas)} lineas)")
    return path


def ejecutar_bloque(con, pais, servicios, sql_file=SQL_SEGURO):
    """Ejecuta el bloque por servicio. Devuelve (ok, errores, asignadas)."""
    ok = err = asig = 0
    errores = []
    for s in servicios:
        cur = con.cursor()
        out = cur.var(oracledb.STRING, 32000)
        try:
            cur.execute(build_runner(s, sql_file), {"out_msg": out})
            msg = out.getvalue() or ""
            n = msg.count("proveedor asignado")
            asig += n
            ok += 1
        except Exception as e:
            err += 1
            errores.append((s, str(e)[:160]))
        finally:
            cur.close()
    return ok, err, asig, errores


def ejecutar_pob_b(con, pais, filas):
    """Poblacion B: completar PROV_DESP con el PROVED existente, sin tocarlo."""
    ser_ids = sorted({f[0] for f in filas})
    antes = q(con, """SELECT COUNT(*) FROM JAMAR.ST_DET d JOIN JAMAR.ST_ENC e
                      ON e.SER=d.SER AND e.C_EMP=d.C_EMP
                      WHERE e.C_EMP=:e AND e.EST='A' AND d.PROVED IS NOT NULL AND d.PROV_DESP IS NULL""",
                e=pais)[0][0]
    cur = con.cursor()
    total = 0
    try:
        for i in range(0, len(ser_ids), 500):
            lote = ser_ids[i:i + 500]
            lst = ",".join(str(x) for x in lote)
            cur.execute(f"""
                UPDATE JAMAR.ST_DET d
                   SET d.PROV_DESP = d.PROVED
                 WHERE d.SER IN ({lst})
                   AND d.PROVED IS NOT NULL
                   AND d.PROV_DESP IS NULL
                   AND EXISTS (SELECT 1 FROM JAMAR.PROV_ART p
                                WHERE p.C_EMP=d.C_EMP AND p.COD=d.COD AND p.N_IDE=d.PROVED)
            """)
            total += cur.rowcount
        con.commit()
    except Exception as e:
        con.rollback()
        print(f"  ERROR en UPDATE: {str(e)[:200]}")
        return 0, 0
    finally:
        cur.close()
    despues = q(con, """SELECT COUNT(*) FROM JAMAR.ST_DET d JOIN JAMAR.ST_ENC e
                        ON e.SER=d.SER AND e.C_EMP=d.C_EMP
                        WHERE e.C_EMP=:e AND e.EST='A' AND d.PROVED IS NOT NULL AND d.PROV_DESP IS NULL""",
                  e=pais)[0][0]
    return total, antes - despues


def reconectar(pais, ambiente, con):
    """Reabre la conexion si el servidor la cerro (ORA-03113 / DPI-1080)."""
    try:
        con.close()
    except Exception:
        pass
    time.sleep(2)
    return connect(pais, ambiente)


def ejecutar_lote(con, pais, ambiente, servicios_lote, filas_lote):
    """Ejecuta un lote de servicios: bloque PL/SQL para A y UPDATE para B.
    Devuelve (con, asignadas, actualizadas, errores[list])"""
    errores = []
    asignadas = actualizadas = 0

    # --- poblacion A: bloque PL/SQL original (variante segura) ---
    ser_a = sorted({f["SER"] for f in filas_lote if f["SER"] in servicios_lote})
    for s in ser_a:
        cur = con.cursor()
        out = cur.var(oracledb.STRING, 32000)
        try:
            cur.execute(build_runner(s), {"out_msg": out})
            msg = out.getvalue() or ""
            asignadas += msg.count("proveedor asignado")
        except Exception as e:
            texto = str(e)
            if "DPY-1001" in texto or "03113" in texto or "not connected" in texto.lower():
                print(f"     [conexion caida en servicio {s}] reconectando...")
                con = reconectar(pais, ambiente, con)
                try:
                    cur = con.cursor()
                    out = cur.var(oracledb.STRING, 32000)
                    cur.execute(build_runner(s), {"out_msg": out})
                    asignadas += (out.getvalue() or "").count("proveedor asignado")
                except Exception as e2:
                    errores.append((s, str(e2)[:140]))
            else:
                errores.append((s, texto[:140]))
        finally:
            try:
                cur.close()
            except Exception:
                pass

    # --- poblacion B: completar PROV_DESP con el PROVED existente ---
    ser_b = sorted({f["SER"] for f in filas_lote if f["SER"] in servicios_lote})
    if ser_b:
        try:
            cur = con.cursor()
            lst = ",".join(str(x) for x in ser_b)
            cur.execute(f"""
                UPDATE JAMAR.ST_DET d
                   SET d.PROV_DESP = d.PROVED
                 WHERE d.C_EMP = :emp
                   AND d.SER IN ({lst})
                   AND d.PROVED IS NOT NULL
                   AND d.PROV_DESP IS NULL
                   AND EXISTS (SELECT 1 FROM JAMAR.ST_ENC e
                                WHERE e.SER=d.SER AND e.C_EMP=d.C_EMP AND e.AGE=d.AGE AND e.EST='A')
                   AND EXISTS (SELECT 1 FROM JAMAR.PROV_ART p
                                WHERE p.C_EMP=d.C_EMP AND p.COD=d.COD AND p.N_IDE=d.PROVED)
            """, emp=pais)
            actualizadas = cur.rowcount
            con.commit()
            cur.close()
        except Exception as e:
            try:
                con.rollback()
            except Exception:
                pass
            errores.append(("UPDATE_B", str(e)[:140]))

    return con, asignadas, actualizadas, errores


def revertir(con, path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    pais = data["pais"]
    filas = data["lineas"]
    print(f"  revirtiendo {len(filas)} lineas de {path}")
    cur = con.cursor()
    n = 0
    try:
        for i in range(0, len(filas), 500):
            lote = filas[i:i + 500]
            for ln in lote:
                cur.execute("""UPDATE JAMAR.ST_DET SET PROVED=:p, PROV_DESP=:d
                                WHERE C_EMP=:e AND AGE=:g AND SER=:s AND CSC=:c""",
                            p=ln["PROVED"], d=ln["PROV_DESP"], e=pais, g=ln.get("AGE"),
                            s=ln["SER"], c=ln["CSC"])
                n += cur.rowcount
        con.commit()
    except Exception as e:
        con.rollback()
        print(f"  ERROR revirtiendo: {str(e)[:200]}")
        return
    finally:
        cur.close()
    print(f"  revertidas {n} lineas")


# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser(description="Barrido de asignacion de proveedor")
    ap.add_argument("--pais", choices=["JA", "JP"])
    ap.add_argument("--ambiente", default="prd", choices=["prd", "dev"])
    ap.add_argument("--poblacion", choices=["A", "B", "AB"],
                    help="A=asignacion real, B=completar PROV_DESP, AB=ambas")
    ap.add_argument("--no-tocar-mas-dias", type=int, default=0,
                    help="ignorar lineas con FEC_MOD mas antiguo que N dias (NULL se incluye)")
    ap.add_argument("--lote", type=int, default=10, help="servicios por lote")
    ap.add_argument("--pausa", type=float, default=0.5, help="pausa entre lotes (seg)")
    ap.add_argument("--ejecutar", action="store_true")
    ap.add_argument("--revertir", help="ruta del snapshot a revertir")
    ap.add_argument("--snapshot", help="ruta donde guardar el snapshot")
    args = ap.parse_args()

    if args.revertir:
        data = json.load(open(args.revertir, encoding="utf-8"))
        con = connect(data["pais"], args.ambiente)
        revertir(con, args.revertir)
        con.close()
        return

    if not args.pais or not args.poblacion:
        sys.exit("Falta --pais y --poblacion")
    con = connect(args.pais, args.ambiente)

    pops = ["A", "B"] if args.poblacion == "AB" else [args.poblacion]
    filas_por_pop = {p: universo(con, args.pais, p, args.no_tocar_mas_dias) for p in pops}
    filas = [f for p in pops for f in filas_por_pop[p]]

    print(f"\n### BARRIDO  pais={args.pais} ambiente={args.ambiente} "
          f"poblacion={args.poblacion}  no_tocar_mas_dias={args.no_tocar_mas_dias}  "
          f"lote={args.lote}\n")
    for p in pops:
        reporte(con, args.pais, filas_por_pop[p], p)

    if not args.ejecutar:
        print("  (simulacion - no se modifico nada; usa --ejecutar para aplicar)")
        con.close()
        return

    if not filas:
        con.close()
        return

    servicios = sorted({f["SER"] for f in filas})
    nlotes = (len(servicios) + args.lote - 1) // args.lote
    print(f"  servicios a procesar: {len(servicios)}   en {nlotes} lotes de {args.lote}")
    print(f"  snapshot: {snapshot(con, args.pais, filas, args.poblacion)}\n")

    total_asig = total_act = 0
    todos_los_errores = []
    for i in range(0, len(servicios), args.lote):
        lote = servicios[i:i + args.lote]
        filas_lote = [f for f in filas if f["SER"] in lote]
        n_a = sum(1 for f in filas_lote if f["PROVED"] is None and f["PROV_DESP"] is None)
        n_b = len(filas_lote) - n_a
        con, asig, act, errs = ejecutar_lote(con, args.pais, args.ambiente, lote, filas_lote)
        total_asig += asig
        total_act += act
        todos_los_errores.extend(errs)
        print(f"  [lote {i // args.lote + 1:>3}/{nlotes}] servicios {lote[0]}..{lote[-1]}  "
              f"A={n_a} B={n_b}  ->  asignadas={asig}  actualizadas_B={act}  errores={len(errs)}")
        for s, e in errs:
            print(f"        ERROR {s}: {e}")
        if args.pausa and i + args.lote < len(servicios):
            time.sleep(args.pausa)

    print(f"\n  TOTAL: asignadas(A)={total_asig}  actualizadas(B)={total_act}  "
          f"errores={len(todos_los_errores)}")

    print("\n  VERIFICACION FINAL")
    for p in pops:
        w = ("d.PROVED IS NULL AND d.PROV_DESP IS NULL" if p == "A"
             else "d.PROVED IS NOT NULL AND d.PROV_DESP IS NULL")
        pend = q(con, f"""SELECT COUNT(*) FROM JAMAR.ST_DET d JOIN JAMAR.ST_ENC e
                          ON e.SER=d.SER AND e.C_EMP=d.C_EMP
                          WHERE e.C_EMP=:e AND e.EST='A' AND {w}""", e=args.pais)[0][0]
        print(f"    lineas de la poblacion {p} pendientes en EST='A': {pend}")
    con.close()


if __name__ == "__main__":
    main()
