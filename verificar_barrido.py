"""
Verifica el barrido contra el snapshot: que se hizo, que NO se toco, y que queda.
  python verificar_barrido.py JA
"""
import glob
import json
import os
import subprocess
import sys

import oracledb

oracledb.init_oracle_client(lib_dir=r"C:\instantclient_21_3")
SNAP_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "snapshots")
SECRETS = {
    ("JA", "prd"): "JAMAR_DB_SEUS_DATABASE_PRD",
    ("JA", "dev"): "JAMAR_DB_SEUS_DATABASE_DEV",
    ("JP", "prd"): "JAMAR_DB_SEUS_DATABASE_PRD_JP",
    ("JP", "dev"): "JAMAR_DB_SEUS_DATABASE_DEV_JP",
}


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


pais = (sys.argv[1] if len(sys.argv) > 1 else "JP").upper()
ambiente = (sys.argv[2] if len(sys.argv) > 2 else "prd").lower()

snaps = sorted(glob.glob(os.path.join(SNAP_DIR, f"snap_{pais}_AB_*.json")))
if not snaps:
    sys.exit(f"no hay snapshot para {pais}")
snap_path = snaps[-1]
data = json.load(open(snap_path, encoding="utf-8"))
print("=" * 100)
print(f"VERIFICACION DEL BARRIDO  {pais}/{ambiente}")
print(f"snapshot: {os.path.basename(snap_path)}   lineas: {len(data['lineas'])}")
print("=" * 100)

cr = gs(SECRETS[(pais, ambiente)])
con = oracledb.connect(user=cr["username"], password=cr["password"],
                       dsn=oracledb.makedsn(cr["host"], int(cr["port"]), sid=cr["dbname"]))

cambios_pa = cambios_pb = 0
prov_cambiados = []
asignados = []
sin_cambiar = []
for ln in data["lineas"]:
    r = q(con, """SELECT PROVED, PROV_DESP FROM JAMAR.ST_DET
                  WHERE C_EMP=:e AND AGE=:g AND SER=:s AND CSC=:c""",
            e=pais, g=ln["AGE"], s=ln["SER"], c=ln["CSC"])
    if not r:
        continue
    proved, prov_desp = r[0]
    if ln["PROVED"] is None and ln["PROV_DESP"] is None:
        if proved is not None:
            cambios_pa += 1
            n = q(con, "SELECT SUBSTR(N_CHE,1,40) FROM JAMAR.PROVEEDOR "
                       "WHERE C_EMP=:e AND N_IDE=:n", e=pais, n=proved)
            asignados.append((ln["SER"], ln["CSC"], ln["COD"], proved,
                              n[0][0] if n else "(sin nombre en PROVEEDOR)"))
        else:
            sin_cambiar.append((ln["SER"], ln["CSC"], ln["COD"]))
    else:
        if proved == ln["PROVED"]:
            cambios_pb += 1
        else:
            prov_cambiados.append((ln["SER"], ln["CSC"], ln["COD"], ln["PROVED"], proved))

print(f"\nPOBLACION A (asignacion real): {cambios_pa} lineas con PROVED ahora")
for s, c, cod, p, n in asignados:
    print(f"   SER={s:<10} CSC={str(c):<5} COD={cod:<12} PROVED={p:<14} {n}")
if sin_cambiar:
    print(f"   SIN ASIGNAR ({len(sin_cambiar)}):")
    for s, c, cod in sin_cambiar:
        print(f"      SER={s} CSC={c} COD={cod}")

print(f"\nPOBLACION B (PROV_DESP completado): {cambios_pb} lineas")
if prov_cambiados:
    print(f"   *** ALERTA: PROVED MODIFICADO en {len(prov_cambiados)} lineas:")
    for s, c, cod, a, b in prov_cambiados:
        print(f"      SER={s} CSC={c} COD={cod}: {a} -> {b}")
else:
    print("   PROVED intacto en todas (0 cambios de proveedor)  <-- correcto")

print("\nPENDIENTES RESTANTES en servicios EST='A':")
for w, titulo in (("d.PROVED IS NULL AND d.PROV_DESP IS NULL", "A (sin proveedor)"),
                   ("d.PROVED IS NOT NULL AND d.PROV_DESP IS NULL", "B (falta PROV_DESP)")):
    rows = q(con, f"""SELECT d.SER, d.CSC, d.COD, d.PROVED, TO_CHAR(d.FEC_MOD,'YYYY-MM-DD'),
                             (SELECT COUNT(*) FROM JAMAR.PROV_ART p
                               WHERE p.C_EMP=d.C_EMP AND p.COD=d.COD AND p.N_IDE=d.PROVED) valido
                        FROM JAMAR.ST_DET d JOIN JAMAR.ST_ENC e
                          ON e.SER=d.SER AND e.C_EMP=d.C_EMP AND e.AGE=d.AGE
                       WHERE e.C_EMP=:e AND e.EST='A' AND {w}
                       ORDER BY d.FEC_MOD DESC NULLS LAST""", e=pais)
    print(f"  -- poblacion {titulo}: {len(rows)}")
    for r in rows[:25]:
        print(f"     SER={r[0]:<10} CSC={str(r[1]):<5} COD={r[2]:<12} PROVED={str(r[3]):<14} "
              f"FEC_MOD={str(r[4]):<12} PROVED_valido={r[5]}")
    if len(rows) > 25:
        print(f"     ... y {len(rows)-25} mas")

print("\nLINEAS INCOHERENTES (PROVED que no existe en PROV_ART para su COD) -- no tocadas:")
for r in q(con, """SELECT d.SER, d.CSC, d.COD, d.PROVED, e.EST, TO_CHAR(d.FEC_MOD,'YYYY-MM-DD')
                     FROM JAMAR.ST_DET d JOIN JAMAR.ST_ENC e
                       ON e.SER=d.SER AND e.C_EMP=d.C_EMP AND e.AGE=d.AGE
                    WHERE e.C_EMP=:e AND e.EST='A' AND d.PROVED IS NOT NULL
                      AND d.PROV_DESP IS NULL
                      AND NOT EXISTS (SELECT 1 FROM JAMAR.PROV_ART p
                                       WHERE p.C_EMP=d.C_EMP AND p.COD=d.COD AND p.N_IDE=d.PROVED)
                    ORDER BY d.SER""", e=pais):
    print(f"   SER={r[0]:<10} CSC={str(r[1]):<5} COD={r[2]:<12} PROVED={r[3]:<14} "
          f"EST={r[4]} FEC_MOD={r[5]}")
con.close()
