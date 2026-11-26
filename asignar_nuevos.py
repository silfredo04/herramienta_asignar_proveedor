"""
Asigna proveedor con el BLOQUE ORIGINAL a los servicios nuevos de un pais y
genera el reporte antes/despues linea por linea.
  python asignar_nuevos.py JP prd 1054082,1054083,...
"""
import json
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
SQL_ORIGINAL = r"C:\jamar-tools\proveedores\asignar_proveedor.sql"


def gs(n):
    o = subprocess.run(["aws", "secretsmanager", "get-secret-value", "--secret-id", n,
                        "--region", "us-east-1"], capture_output=True, text=True, check=True)
    return json.loads(json.loads(o.stdout)["SecretString"])


def q(con, sql, **k):
    c = con.cursor()
    c.execute(sql, k or {})
    r = c.fetchall()
    c.close()
    return r


def split_put_line(text):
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


def build_runner(ser):
    with open(SQL_ORIGINAL, encoding="utf-8") as f:
        block = f.read()
    lines = [l for l in block.splitlines() if not l.strip().startswith("--")]
    block = "\n".join(lines).replace("&Ser", str(ser)).strip()
    if block.endswith("/"):
        block = block[:-1].strip()
    block = split_put_line(block)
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


pais = sys.argv[1].upper()
amb = sys.argv[2].lower()
servicios = [int(x) for x in sys.argv[3].split(",")]

cr = gs(SECRETS[(pais, amb)])
con = oracledb.connect(user=cr["username"], password=cr["password"],
                       dsn=oracledb.makedsn(cr["host"], int(cr["port"]), sid=cr["dbname"]))

# ---------- ANTES ----------
antes = {}
lst = ",".join(str(x) for x in servicios)
sql_antes = f"""SELECT d.SER, d.CSC, d.COD, d.PROVED, d.PROV_DESP,
                      (SELECT SUBSTR(i.NOM,1,42) FROM JAMAR.ARTICULO i
                        WHERE i.C_EMP=d.C_EMP AND i.COD=d.COD) descr,
                      (SELECT COUNT(*) FROM JAMAR.PROV_ART p
                        WHERE p.C_EMP=d.C_EMP AND p.COD=d.COD) n_pa
                 FROM JAMAR.ST_DET d
                WHERE d.C_EMP=:e AND d.SER IN ({lst})
                ORDER BY d.SER, d.CSC"""
for r in q(con, sql_antes, e=pais):
    antes[(r[0], r[1])] = r

print("=" * 118)
print(f"  ASIGNACION DE PROVEEDOR - BLOQUE ORIGINAL | {pais}/{amb} | {len(servicios)} servicios")
print("=" * 118)

# ---------- EJECUCION ----------
log_bloque = {}
for s in servicios:
    cur = con.cursor()
    out = cur.var(oracledb.STRING, 32000)
    try:
        cur.execute(build_runner(s), {"out_msg": out})
        log_bloque[s] = (out.getvalue() or "").strip()
    except Exception as e:
        log_bloque[s] = f"ERROR: {str(e)[:200]}"
    finally:
        cur.close()

# ---------- DESPUES ----------
print()
print(f"  {'SER':<10} {'CSC':<4} {'COD':<12} {'ARTICULO':<44} {'PROVED ANTES':<14} {'PROVED AHORA':<14} "
      f"{'PROV_DESP':<14} {'PROVEEDOR':<34} {'CAMBIO'}")
print("  " + "-" * 116)
resumen = []
for s in servicios:
    filas = [v for k, v in antes.items() if k[0] == s]
    for (ser, csc, cod, p_ant, pd_ant, descr, n_pa) in filas:
        r = q(con, """SELECT d.PROVED, d.PROV_DESP FROM JAMAR.ST_DET d
                      WHERE d.C_EMP=:e AND d.SER=:s AND d.CSC=:c""",
                e=pais, s=ser, c=csc)
        p_now, pd_now = (r[0][0], r[0][1]) if r else (None, None)
        nom = ""
        if p_now:
            n = q(con, "SELECT SUBSTR(N_CHE,1,32) FROM JAMAR.PROVEEDOR "
                       "WHERE C_EMP=:e AND N_IDE=:n", e=pais, n=p_now)
            nom = n[0][0] if n else "(no esta en PROVEEDOR)"
        if p_ant is None and p_now is not None:
            cambio = "ASIGNADO"
        elif p_ant != p_now:
            cambio = f"REESCRITO {p_ant}->{p_now}"
        elif pd_ant is None and pd_now is not None:
            cambio = "solo PROV_DESP"
        else:
            cambio = "sin cambio"
        resumen.append((ser, csc, cod, descr, p_ant, p_now, pd_now, nom, cambio, log_bloque.get(s, "")))
        print(f"  {ser:<10} {csc:<4} {cod:<12} {str(descr or '-')[:42]:<44} {str(p_ant or '-'):<14} "
              f"{str(p_now or '-'):<14} {str(pd_now or '-'):<14} {nom:<34} {cambio}")

print()
print("=" * 118)
print("  SALIDA LITERAL DEL BLOQUE")
print("=" * 118)
for s in servicios:
    print(f"\n  --- servicio {s} ---")
    for linea in [l for l in log_bloque.get(s, "").split("\n") if l.strip()]:
        print("   | " + linea)

print()
print("=" * 118)
print("  RESUMEN")
print("=" * 118)
asignados = [r for r in resumen if r[8] == "ASIGNADO"]
reescritos = [r for r in resumen if r[8].startswith("REESCRITO")]
solo_desc = [r for r in resumen if r[8] == "solo PROV_DESP"]
sin_cambio = [r for r in resumen if r[8] == "sin cambio"]
print(f"  lineas procesadas            : {len(resumen)}")
print(f"  ASIGNADAS (sin proveedor)     : {len(asignados)}")
print(f"  solo PROV_DESP completada     : {len(solo_desc)}")
print(f"  PROVED reescritos            : {len(reescritos)}")
print(f"  sin cambio                   : {len(sin_cambio)}")
for r in reescritos:
    print(f"     *** {r[0]} CSC={r[1]} COD={r[2]}: {r[4]} -> {r[5]}")
con.close()
