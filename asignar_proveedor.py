"""
asignar_proveedor.py  --  Puente para el bloque PL/SQL de asignacion de proveedor.

  (dry-run SIEMPRE automatico; --ejecutar aplica los cambios)

  python asignar_proveedor.py --pais JA --ser 123
  python asignar_proveedor.py --pais JA --ser 123,456 --ejecutar
  python asignar_proveedor.py --pais JP --ser 1000-1010 --ejecutar
  python asignar_proveedor.py --pais JA --servicios-info

  --ser acepta:  "123"  |  "123,456"  |  "1000-1010"  |  "123, 500-505"

Paises:   JA = Colombia   |   JP = Panama
Ambiente: prd (default) | dev
"""
import argparse
import json
import os
import subprocess
import sys

import oracledb

oracledb.init_oracle_client(lib_dir=r"C:\instantclient_21_3")

SECRETS = {
    ("JA", "prd"): "JAMAR_DB_SEUS_DATABASE_PRD",
    ("JA", "dev"): "JAMAR_DB_SEUS_DATABASE_DEV",
    ("JP", "prd"): "JAMAR_DB_SEUS_DATABASE_PRD_JP",
    ("JP", "dev"): "JAMAR_DB_SEUS_DATABASE_DEV_JP",
}

MARCA_DEF = {"JA": "TORONTO", "JP": "KANDY"}

SQL_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "asignar_proveedor.sql")

RAMA_TXT = {
    "a": "a) PROV_ART directo  -> el articulo YA tiene proveedor asignado",
    "b": "b) misma MARCA      -> se toma el proveedor mas reciente de la marca del articulo",
    "c": "c) marca por DEFECTO -> se crea un PROV_ART nuevo desde la marca por defecto",
    "x": "sin coincidencia    -> quedaria SIN PROVEEDOR (NULL)",
}


# --------------------------------------------------------------------------- #
# utilidades
# --------------------------------------------------------------------------- #
def get_secret(name, region="us-east-1"):
    out = subprocess.run(
        ["aws", "secretsmanager", "get-secret-value", "--secret-id", name,
         "--region", region], capture_output=True, text=True, check=True)
    payload = json.loads(out.stdout)
    blob = payload.get("SecretString")
    if blob is None:
        import base64
        blob = base64.b64decode(payload["SecretBinary"]).decode()
    return json.loads(blob)


def connect(pais, ambiente="prd"):
    key = (pais, ambiente)
    if key not in SECRETS:
        sys.exit(f"Ambiente invalido: {pais}/{ambiente}")
    c = get_secret(SECRETS[key])
    dsn = oracledb.makedsn(c["host"], int(c["port"]), sid=c["dbname"])
    con = oracledb.connect(user=c["username"], password=c["password"], dsn=dsn)
    con.nls_timestamp_format = "YYYY-MM-DD HH24:MI:SS"
    return con


def q(con, sql, **kw):
    cur = con.cursor()
    try:
        cur.execute(sql, kw or {})
        return cur.fetchall()
    finally:
        cur.close()


def parse_ser(spec):
    """'123' | '1,2' | '10-20' | '1, 30-35'  ->  lista ordenada de SER"""
    out = []
    for tok in spec.replace(";", ",").split(","):
        tok = tok.strip()
        if not tok:
            continue
        if "-" in tok:
            a, b = tok.split("-", 1)
            a, b = int(a.strip()), int(b.strip())
            if b < a:
                a, b = b, a
            out.extend(range(a, b + 1))
        else:
            out.append(int(tok))
    seen, res = set(), []
    for x in out:
        if x not in seen:
            seen.add(x)
            res.append(x)
    return res


def _split_put_line(text):
    """DBMS_OUTPUT.PUT_LINE( <expr> );  ->  l_log := l_log || ( <expr> ) || CHR(10);
    Escaner de parentesis balanceado (no regex fragil)."""
    out = []
    i = 0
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


def build_runner(ser):
    """El bloque original + captura de salida + captura de error."""
    with open(SQL_FILE, encoding="utf-8") as f:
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
# consultas
# --------------------------------------------------------------------------- #
SQL_LINEAS = """
SELECT d.CSC, d.COD, d.PROVED, d.PROV_DESP,
       (SELECT COUNT(*) FROM JAMAR.PROV_ART p
         WHERE p.C_EMP=d.C_EMP AND p.COD=d.COD) n_prov_art,
       (SELECT MIN(p.N_IDE) FROM JAMAR.PROV_ART p
         WHERE p.C_EMP=d.C_EMP AND p.COD=d.COD) nide_a,
       (SELECT TRIM(i.MARCA_PROD) FROM JAMAR.ARTICULO i
         WHERE i.C_EMP=d.C_EMP AND i.COD=d.COD) marca,
       (SELECT MIN(p.N_IDE) FROM (
            SELECT p2.N_IDE FROM JAMAR.ARTICULO i2 JOIN JAMAR.PROV_ART p2
              ON p2.C_EMP=i2.C_EMP AND p2.COD=i2.COD
             WHERE i2.C_EMP=d.C_EMP AND TRIM(i2.MARCA_PROD) =
                   (SELECT TRIM(i3.MARCA_PROD) FROM JAMAR.ARTICULO i3
                     WHERE i3.C_EMP=d.C_EMP AND i3.COD=d.COD)
             ORDER BY p2.FEC_ACT DESC) p) nide_b,
       (SELECT MIN(p.N_IDE) FROM (
            SELECT p2.N_IDE FROM JAMAR.ARTICULO i2 JOIN JAMAR.PROV_ART p2
              ON p2.C_EMP=i2.C_EMP AND p2.COD=i2.COD
             WHERE i2.C_EMP=d.C_EMP AND TRIM(i2.MARCA_PROD)=:md
             ORDER BY p2.FEC_ACT DESC) p) nide_c,
       (SELECT SUBSTR(i.NOM,1,45) FROM JAMAR.ARTICULO i
         WHERE i.C_EMP=d.C_EMP AND i.COD=d.COD) desc_articulo
  FROM JAMAR.ST_DET d
 WHERE d.SER = :s AND d.C_EMP = :e
   AND (d.PROVED IS NULL OR d.PROV_DESP IS NULL)
 ORDER BY d.CSC
"""


def nombre_proveedor(con, pais, n_ide):
    if not n_ide:
        return None
    r = q(con, """SELECT SUBSTR(N_CHE,1,38) FROM JAMAR.PROVEEDOR
                  WHERE C_EMP=:e AND N_IDE=:n""", e=pais, n=n_ide)
    return r[0][0] if r else "(sin registro en PROVEEDOR)"


def nombre_proveedor_cache(con, pais, n_ides):
    cache = {}
    for n in set(x for x in n_ides if x):
        cache[n] = nombre_proveedor(con, pais, n)
    return cache


def estado_servicios(con, pais, ser):
    print("=" * 108)
    print(f"  1) ESTADO DE LOS SERVICIOS  [{pais}]  ({len(ser)} solicitado/s)")
    print("=" * 108)
    sql = """SELECT e.SER, e.C_EMP, e.AGE, e.EST,
                    (SELECT COUNT(*) FROM JAMAR.ST_DET d WHERE d.SER=e.SER AND d.C_EMP=e.C_EMP) lineas,
                    (SELECT COUNT(*) FROM JAMAR.ST_DET d WHERE d.SER=e.SER AND d.C_EMP=e.C_EMP
                       AND (d.PROVED IS NULL OR d.PROV_DESP IS NULL)) a_procesar
               FROM JAMAR.ST_ENC e WHERE e.SER IN ({s}) ORDER BY e.SER""".format(
        s=",".join(str(x) for x in ser))
    rows = q(con, sql)
    vistos = {r[0] for r in rows}
    faltantes = [x for x in ser if x not in vistos]
    if rows:
        print(f"  {'SER':<12} {'EMP':<5} {'AGE':<5} {'EST':<5} {'LINEAS':>7} {'A_PROCESAR':>12}  ESTADO")
        for s, emp, age, est, lin, proc in rows:
            if est != "A":
                estado = "NO SE PROCESA  (el bloque exige EST='A')"
            elif proc == 0:
                estado = "sin lineas pendientes -> no hace nada"
            elif proc != lin:
                estado = f"ATENCION: {lin - proc} linea(s) con PROVED puesto serian REASIGNADAS"
            else:
                estado = "ok - todas las lineas sin proveedor"
            print(f"  {s:<12} {emp:<5} {age:<5} {est:<5} {lin:>7} {proc:>12}  {estado}")
    if faltantes:
        print(f"  NO EXISTEN en ST_ENC: {', '.join(str(x) for x in faltantes)}")
    print()
    return rows


def simulacion(con, pais, ser):
    print("=" * 108)
    print(f"  2) SIMULACION DETALLADA (no modifica nada)   marca por defecto: {MARCA_DEF[pais]}")
    print("=" * 108)
    tot = {"a": 0, "b": 0, "c": 0, "x": 0, "nuevo": 0, "reassign": 0, "lineas": 0}
    for s in ser:
        est = q(con, "SELECT EST FROM JAMAR.ST_ENC WHERE SER=:s AND C_EMP=:e",
                s=int(s), e=pais)
        if not est:
            print(f"\n  >>> Servicio {s}: NO EXISTE en ST_ENC -> el bloque imprime 'no existe' y sale.")
            continue
        if est[0][0] != "A":
            print(f"\n  >>> Servicio {s}: EST={est[0][0]} (no 'A') -> el bloque imprime 'no esta en estado A' y sale.")
            continue
        rows = q(con, SQL_LINEAS, s=int(s), e=pais, md=MARCA_DEF[pais])
        if not rows:
            print(f"\n  >>> Servicio {s}: sin lineas pendientes (proved y prov_desp completos).")
            continue

        cache = nombre_proveedor_cache(con, pais,
                                        [r[5] for r in rows] + [r[7] for r in rows] + [r[8] for r in rows]
                                        + [r[2] for r in rows] + [r[3] for r in rows])
        enc = q(con, "SELECT AGE, EST FROM JAMAR.ST_ENC WHERE SER=:s AND C_EMP=:e",
                s=int(s), e=pais)[0]
        srv = {"a": 0, "b": 0, "c": 0, "x": 0, "nuevo": 0, "reassign": 0}
        print(f"\n  >>> Servicio {s}   (empresa {pais}, agencia {enc[0]}, estado {enc[1]})   "
              f"lineas a procesar: {len(rows)}")
        for i, (csc, cod, proved, prov_desp, nprov, nide_a, marca, nide_b, nide_c, desc) in enumerate(rows, 1):
            if nide_a is not None:
                rama, nuevo, crea = "a", nide_a, False
            elif nide_b is not None:
                rama, nuevo, crea = "b", nide_b, True
            elif nide_c is not None:
                rama, nuevo, crea = "c", nide_c, True
            else:
                rama, nuevo, crea = "x", None, True
            # NOTA: el INSERT INTO prov_art esta DENTRO del manejador WHEN NO_DATA_FOUND
            # de la rama (a). Por lo tanto se crea un PROV_ART nuevo SIEMPRE que el COD
            # no tenga PROV_ART previo, incluso si la rama (b) o (c) resuelven el proveedor.
            crea = (nprov == 0)
            tot[rama] += 1
            srv[rama] += 1
            tot["lineas"] += 1
            if crea:
                tot["nuevo"] += 1
                srv["nuevo"] += 1
            if proved is not None and nuevo is not None and proved != nuevo:
                tot["reassign"] += 1
                srv["reassign"] += 1

            print(f"\n   [{i}] CSC={csc}  COD={cod}  {desc or '(sin descripcion en ARTICULO)'}")
            if marca:
                print(f"        marca del articulo      : {marca}")
            print(f"        PROVED actual            : {proved or '(vacio)'}"
                  f"{'   [' + str(cache.get(proved)) + ']' if proved else ''}")
            print(f"        PROV_DESP actual         : {prov_desp or '(vacio)'}")
            print(f"        PROV_ART existentes p/COD: {nprov}"
                  + ("   <-- AMBIGUO: el bloque usa ROWNUM=1 (sin ORDER BY), la eleccion es NO DETERMINISTA"
                     if nprov and nprov > 1 else ""))
            print(f"        rama a (directo)         : {nide_a or '-'}")
            print(f"        rama b (misma marca)     : {nide_b or '-'}")
            print(f"        rama c (marca defecto)   : {nide_c or '-'}")
            if nuevo:
                print(f"        ==> PROVEEDOR A ASIGNAR   : {nuevo}  ({cache.get(nuevo)})")
            else:
                print(f"        ==> PROVEEDOR A ASIGNAR   : (ninguno)  -> quedaria SIN ASIGNAR")
            print(f"        ruta                     : {RAMA_TXT[rama]}")
            print(f"        creara PROV_ART nuevo    : {'SI' if crea else 'no'}"
                  + (f"   (nuevo registro cod={cod}, n_ide={nuevo}, copiando los datos de "
                     f"PROV_ART n_ide={nuevo}, fec_act=SYSDATE, version={nuevo and 'copiada'})"
                     if crea else ""))
            if proved is not None and nuevo is not None and proved != nuevo:
                print(f"        *** RIESGO: REESCRIBE PROVED {proved} -> {nuevo}")
            if rama == "x":
                print(f"        *** AVISO: quedaria con PROVED NULL")
        print(f"\n   --- resumen servicio {s}: {len(rows)} linea(s) | "
              f"rama a={srv['a']} b={srv['b']} c={srv['c']} sin_match={srv['x']} | "
              f"PROV_ART nuevos={srv['nuevo']} | REASIGNACIONES={srv['reassign']}")
    print()
    print("  RESUMEN GENERAL DE LA SIMULACION")
    print(f"    lineas a procesar        : {tot['lineas']}")
    print(f"    rama a (PROV_ART directo): {tot['a']}")
    print(f"    rama b (misma marca)     : {tot['b']}")
    print(f"    rama c (marca por defecto): {tot['c']}")
    print(f"    PROV_ART nuevos a crear   : {tot['nuevo']}   "
          f"(el INSERT va dentro del manejador WHEN NO_DATA_FOUND de la rama 'a': "
          f"se crea en cuanto el COD no tenga PROV_ART previo, aunque la rama b o c resuelva el proveedor)")
    print(f"    sin coincidencia (NULL)  : {tot['x']}")
    print(f"    REASIGNACIONES de PROVED : {tot['reassign']}")
    print()
    return tot


def ejecutar(con, pais, ser, ambiente="prd"):
    print("=" * 108)
    print("  3) EJECUCION del bloque PL/SQL original (hace COMMIT por servicio)")
    print("=" * 108)
    resultados = []
    for s in ser:
        print(f"\n  --- servicio {s} ---")
        runner = build_runner(s)
        cur = con.cursor()
        out = cur.var(oracledb.STRING, 32000)
        try:
            cur.execute(runner, {"out_msg": out})
            msg = out.getvalue() or ""
            for linea in [l for l in msg.split("\n") if l.strip()]:
                print("   | " + linea)
            resultados.append((s, "OK", msg.count("proveedor asignado")))
        except Exception as e:
            print(f"   | ERROR: {type(e).__name__}: {str(e)[:300]}")
            resultados.append((s, "ERROR", 0))
        finally:
            cur.close()
    return resultados


def verificar(con, pais, ser):
    print()
    print("=" * 108)
    print("  4) VERIFICACION POST-EJECUCION (estado final en ST_DET)")
    print("=" * 108)
    for s in ser:
        rows = q(con, """SELECT d.CSC, d.COD, d.PROVED, d.PROV_DESP,
                                (SELECT SUBSTR(p.N_CHE,1,30) FROM JAMAR.PROVEEDOR p
                                  WHERE p.C_EMP=d.C_EMP AND p.N_IDE=d.PROVED) prov_nom
                           FROM JAMAR.ST_DET d
                          WHERE d.SER=:s AND d.C_EMP=:e ORDER BY d.CSC""",
                    s=int(s), e=pais)
        if not rows:
            continue
        pendientes = [r for r in rows if r[2] is None or r[3] is None]
        print(f"\n  Servicio {s}: {len(rows)} linea(s) | pendientes: {len(pendientes)}")
        for csc, cod, proved, prov_desp, nom in rows:
            marca = "OK " if (proved and prov_desp) else "!! "
            print(f"    {marca}CSC={str(csc):<4} COD={str(cod):<12} PROVED={str(proved or '-'):<12} "
                  f"PROV_DESP={str(prov_desp or '-'):<12} {nom or ''}")


# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser(description="Asignar proveedor a lineas de ST_DET")
    ap.add_argument("--pais", required=True, choices=["JA", "JP"], help="JA=Colombia  JP=Panama")
    ap.add_argument("--ambiente", default="prd", choices=["prd", "dev"])
    ap.add_argument("--ser", help="servicios: '123' | '1,2' | '10-20' | '1, 30-35'")
    ap.add_argument("--ejecutar", action="store_true", help="aplica los cambios (COMMIT)")
    ap.add_argument("--servicios-info", action="store_true",
                    help="lista servicios EST='A' con lineas pendientes")
    args = ap.parse_args()

    con = connect(args.pais, args.ambiente)

    if args.servicios_info:
        print(f"Servicios EST='A' con lineas pendientes en {args.pais}/{args.ambiente}:")
        for r in q(con, """
            SELECT e.SER, e.AGE, e.EST,
                   (SELECT COUNT(*) FROM JAMAR.ST_DET d WHERE d.SER=e.SER AND d.C_EMP=e.C_EMP
                      AND (d.PROVED IS NULL OR d.PROV_DESP IS NULL)) pend,
                   (SELECT COUNT(*) FROM JAMAR.ST_DET d WHERE d.SER=e.SER AND d.C_EMP=e.C_EMP) tot
              FROM JAMAR.ST_ENC e WHERE e.C_EMP=:e AND e.EST='A'
              ORDER BY pend DESC FETCH FIRST 80 ROWS ONLY""", e=args.pais):
            print(f"   SER={r[0]:<10} AGE={r[1]:<4} EST={r[2]:<3} pendientes={r[3]:<5} total={r[4]}")
        con.close()
        return

    if not args.ser:
        sys.exit("Falta --ser")
    ser = parse_ser(args.ser)
    print(f"\n### PAIS: {'Colombia (JA)' if args.pais == 'JA' else 'Panama (JP)'} | "
          f"AMBIENTE: {args.ambiente} | SERVICIOS: {', '.join(str(x) for x in ser)}\n")

    estado_servicios(con, args.pais, ser)
    simulacion(con, args.pais, ser)

    if args.ejecutar:
        res = ejecutar(con, args.pais, ser, args.ambiente)
        verificar(con, args.pais, ser)
        print("\n  RESUMEN DE EJECUCION")
        for s, st, n in res:
            print(f"    servicio {s}: {st} ({n} linea(s) asignada(s))")
    else:
        print("  (solo simulacion - no se ejecuto nada; usa --ejecutar para aplicar)")

    con.close()


if __name__ == "__main__":
    main()
