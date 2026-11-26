"""
Estado pendiente de Panama (JP) para decidir si hace falta otro barrido.
  python estado_panama.py [prd|dev]
"""
import json
import subprocess
import sys

import oracledb

oracledb.init_oracle_client(lib_dir=r"C:\instantclient_21_3")
SECRETS = {"prd": "JAMAR_DB_SEUS_DATABASE_PRD_JP", "dev": "JAMAR_DB_SEUS_DATABASE_DEV_JP"}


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


amb = (sys.argv[1] if len(sys.argv) > 1 else "prd").lower()
cr = gs(SECRETS[amb])
con = oracledb.connect(user=cr["username"], password=cr["password"],
                       dsn=oracledb.makedsn(cr["host"], int(cr["port"]), sid=cr["dbname"]))
print(f"=== PANAMA / {amb.upper()}  host={cr['host']}  user={cr['username']} ===\n")

print("1) ESTADO DE LOS SERVICIOS (ST_ENC)")
for r in q(con, """SELECT EST, COUNT(*) FROM JAMAR.ST_ENC WHERE C_EMP='JP' GROUP BY EST ORDER BY 2 DESC"""):
    nota = "  <- el bloque procesa estos" if r[0] == "A" else ""
    print(f"   EST={r[0]!r:<5} servicios={r[1]:>8}{nota}")

print("\n2) LINEAS PENDIENTES POR EST Y TIPO (ST_DET)")
for r in q(con, """
    SELECT e.EST,
           COUNT(*) total,
           SUM(CASE WHEN d.PROVED IS NULL AND d.PROV_DESP IS NULL THEN 1 ELSE 0 END) A_ambas_null,
           SUM(CASE WHEN d.PROVED IS NOT NULL AND d.PROV_DESP IS NULL THEN 1 ELSE 0 END) B_solo_desp,
           SUM(CASE WHEN d.PROVED IS NULL AND d.PROV_DESP IS NOT NULL THEN 1 ELSE 0 END) solo_proved,
           SUM(CASE WHEN d.PROVED IS NOT NULL AND d.PROV_DESP IS NOT NULL THEN 1 ELSE 0 END) completas
      FROM JAMAR.ST_DET d JOIN JAMAR.ST_ENC e
        ON e.SER=d.SER AND e.C_EMP=d.C_EMP AND e.AGE=d.AGE
     WHERE e.C_EMP='JP' GROUP BY e.EST ORDER BY e.EST"""):
    print(f"   EST={r[0]!r:<5} total={r[1]:>7}  A_ambas_null={r[2]:>6}  B_solo_desp={r[3]:>6}  "
          f"solo_proved={r[4]:<5} completas={r[5]}")

print("\n3) PENDIENTES EN SERVICIOS 'A' (lo que el bloque SI procesa), por antiguedad")
for r in q(con, """
    SELECT CASE WHEN d.FEC_MOD IS NULL THEN 'sin FEC_MOD'
                WHEN d.FEC_MOD >= TRUNC(SYSDATE)-7 THEN 'ultimos 7 dias'
                WHEN d.FEC_MOD >= TRUNC(SYSDATE)-30 THEN '7-30 dias'
                WHEN d.FEC_MOD >= TRUNC(SYSDATE)-180 THEN '30-180 dias'
                ELSE 'mas de 180 dias' END rango,
           COUNT(*) lineas, COUNT(DISTINCT d.SER) servicios,
           SUM(CASE WHEN d.PROVED IS NULL AND d.PROV_DESP IS NULL THEN 1 ELSE 0 END) A,
           SUM(CASE WHEN d.PROVED IS NOT NULL AND d.PROV_DESP IS NULL THEN 1 ELSE 0 END) B
      FROM JAMAR.ST_DET d JOIN JAMAR.ST_ENC e
        ON e.SER=d.SER AND e.C_EMP=d.C_EMP AND e.AGE=d.AGE
     WHERE e.C_EMP='JP' AND e.EST='A' AND (d.PROVED IS NULL OR d.PROV_DESP IS NULL)
     GROUP BY CASE WHEN d.FEC_MOD IS NULL THEN 'sin FEC_MOD'
                WHEN d.FEC_MOD >= TRUNC(SYSDATE)-7 THEN 'ultimos 7 dias'
                WHEN d.FEC_MOD >= TRUNC(SYSDATE)-30 THEN '7-30 dias'
                WHEN d.FEC_MOD >= TRUNC(SYSDATE)-180 THEN '30-180 dias'
                ELSE 'mas de 180 dias' END
     ORDER BY 1"""):
    print(f"   {r[0]:<18} lineas={r[1]:<5} servicios={r[2]:<5} A(sin proveedor)={r[3]:<4} B(falta PROV_DESP)={r[4]}")

print("\n4) DETALLE DE LAS PENDIENTES EN SERVICIOS 'A'")
for r in q(con, """
    SELECT d.SER, d.CSC, d.COD, d.PROVED, d.PROV_DESP, TO_CHAR(d.FEC_MOD,'YYYY-MM-DD'),
           (SELECT COUNT(*) FROM JAMAR.PROV_ART p WHERE p.C_EMP=d.C_EMP AND p.COD=d.COD) n_prov_art,
           (SELECT COUNT(*) FROM JAMAR.PROV_ART p WHERE p.C_EMP=d.C_EMP AND p.COD=d.COD
              AND p.N_IDE=d.PROVED) proved_valido
      FROM JAMAR.ST_DET d JOIN JAMAR.ST_ENC e
        ON e.SER=d.SER AND e.C_EMP=d.C_EMP AND e.AGE=d.AGE
     WHERE e.C_EMP='JP' AND e.EST='A' AND (d.PROVED IS NULL OR d.PROV_DESP IS NULL)
     ORDER BY d.PROVED NULLS FIRST, d.SER"""):
    tipo = "A(sin proveedor)" if r[3] is None else "B(falta PROV_DESP)"
    print(f"   SER={r[0]:<10} CSC={str(r[1]):<5} COD={r[2]:<12} PROVED={str(r[3] or '-'):<14} "
          f"PROV_DESP={str(r[4] or '-'):<14} FEC_MOD={str(r[5] or '-'):<12} "
          f"prov_art={r[6]} valido={r[7]}  {tipo}")

print("\n5) CALIDAD: PROVED en blanco o huerfano (los que el barrido podria dejar mal)")
print("   PROV_ART con N_IDE en blanco:")
for r in q(con, """SELECT COUNT(*) FROM JAMAR.PROV_ART WHERE C_EMP='JP' AND (TRIM(N_IDE) IS NULL OR TRIM(N_IDE)='')"""):
    print(f"      {r[0]}")
print("   ST_DET (EST='A') con PROVED en blanco:")
for r in q(con, """SELECT COUNT(*) FROM JAMAR.ST_DET d JOIN JAMAR.ST_ENC e
                    ON e.SER=d.SER AND e.C_EMP=d.C_EMP AND e.AGE=d.AGE
                    WHERE e.C_EMP='JP' AND e.EST='A' AND (TRIM(d.PROVED) IS NULL OR TRIM(d.PROVED)='')"""):
    print(f"      {r[0]}")
print("   ST_DET (EST='A') con PROVED que NO existe en PROVEEDOR:")
for r in q(con, """SELECT COUNT(*) FROM JAMAR.ST_DET d JOIN JAMAR.ST_ENC e
                    ON e.SER=d.SER AND e.C_EMP=d.C_EMP AND e.AGE=d.AGE
                    WHERE e.C_EMP='JP' AND e.EST='A' AND d.PROVED IS NOT NULL
                      AND NOT EXISTS(SELECT 1 FROM JAMAR.PROVEEDOR p
                                     WHERE p.C_EMP=d.C_EMP AND p.N_IDE=d.PROVED)"""):
    print(f"      {r[0]}")

print("\n6) COBERTURA DEL ULTIMO BARRIDO (JP) - que se resolvio y que no")
snap = sorted(__import__("glob").glob(r"C:\jamar-tools\snapshots\snap_JP_AB_*.json"))
if snap:
    d = json.load(open(snap[-1], encoding="utf-8"))
    a_ok = b_ok = 0
    for ln in d["lineas"]:
        r = q(con, """SELECT PROVED, PROV_DESP FROM JAMAR.ST_DET
                      WHERE C_EMP='JP' AND AGE=:g AND SER=:s AND CSC=:c""",
                g=ln["AGE"], s=ln["SER"], c=ln["CSC"])
        if not r:
            continue
        if ln["PROVED"] is None and ln["PROV_DESP"] is None:
            if r[0][0] is not None:
                a_ok += 1
        else:
            if r[0][0] == ln["PROVED"] and r[0][1] == ln["PROVED"]:
                b_ok += 1
    print(f"   lineas del snapshot: {len(d['lineas'])}")
    print(f"   poblacion A resueltas: {a_ok}")
    print(f"   poblacion B resueltas: {b_ok}")
con.close()
