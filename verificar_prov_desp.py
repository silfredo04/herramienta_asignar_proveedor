"""Verifica si PROV_DESP debe ser = PROVED, y si el PROVED existente es coherente."""
import json
import subprocess
import oracledb

oracledb.init_oracle_client(lib_dir=r"C:\instantclient_21_3")
SECRETS = {
    ("JA", "prd"): "JAMAR_DB_SEUS_DATABASE_PRD",
    ("JP", "prd"): "JAMAR_DB_SEUS_DATABASE_PRD_JP",
}


def gs(n):
    o = subprocess.run(["aws", "secretsmanager", "get-secret-value", "--secret-id", n,
                        "--region", "us-east-1"], capture_output=True, text=True, check=True)
    return json.loads(json.loads(o.stdout)["SecretString"])


def q(con, s, **k):
    c = con.cursor()
    c.execute(s, k or {})
    r = c.fetchall()
    c.close()
    return r


for (pais, amb), sec in SECRETS.items():
    cr = gs(sec)
    con = oracledb.connect(user=cr["username"], password=cr["password"],
                           dsn=oracledb.makedsn(cr["host"], int(cr["port"]), sid=cr["dbname"]))
    print("=" * 96)
    print(f"{pais}/{amb}")
    print("=" * 96)

    print("\n1) En lineas COMPLETAS (ambos puestos), PROV_DESP == PROVED ?")
    r = q(con, """SELECT COUNT(*) total,
                     SUM(CASE WHEN PROVED = PROV_DESP THEN 1 ELSE 0 END) iguales,
                     SUM(CASE WHEN PROVED <> PROV_DESP THEN 1 ELSE 0 END) distintos
                FROM JAMAR.ST_DET WHERE C_EMP=:e AND PROVED IS NOT NULL AND PROV_DESP IS NOT NULL""",
            e=pais)[0]
    print(f"   lineas completas={r[0]}  PROV_DESP = PROVED en {r[1]}  ({100.0*r[1]/r[0] if r[0] else 0:.1f}%)")
    print(f"   PROV_DESP distinto de PROVED: {r[2]}   (ejemplos:)")
    for x in q(con, """SELECT PROVED, PROV_DESP FROM JAMAR.ST_DET
                       WHERE C_EMP=:e AND PROVED IS NOT NULL AND PROV_DESP IS NOT NULL
                         AND PROVED <> PROV_DESP FETCH FIRST 5 ROWS ONLY""", e=pais):
        print(f"      PROVED={x[0]!r}  PROV_DESP={x[1]!r}")

    print("\n2) Poblacion B: PROVED puesto + PROV_DESP NULL, en servicios EST='A'")
    r = q(con, """
        SELECT COUNT(*) lineas,
          SUM(CASE WHEN EXISTS(SELECT 1 FROM JAMAR.PROV_ART p
                                WHERE p.C_EMP=d.C_EMP AND p.COD=d.COD AND p.N_IDE=d.PROVED)
                   THEN 1 ELSE 0 END) proved_coherente,
          SUM(CASE WHEN NOT EXISTS(SELECT 1 FROM JAMAR.PROV_ART p
                                WHERE p.C_EMP=d.C_EMP AND p.COD=d.COD AND p.N_IDE=d.PROVED)
                   THEN 1 ELSE 0 END) proved_incoherente,
          SUM(CASE WHEN EXISTS(SELECT 1 FROM JAMAR.PROVEEDOR p
                                WHERE p.C_EMP=d.C_EMP AND p.N_IDE=d.PROVED)
                   THEN 1 ELSE 0 END) existe_en_PROVEEDOR
        FROM JAMAR.ST_DET d JOIN JAMAR.ST_ENC e ON e.SER=d.SER AND e.C_EMP=d.C_EMP
        WHERE e.C_EMP=:e AND e.EST='A' AND d.PROVED IS NOT NULL AND d.PROV_DESP IS NULL""", e=pais)[0]
    print(f"   lineas                       = {r[0]}")
    print(f"   PROVED existe en PROV_ART del mismo COD = {r[1]}  <-- el proveedor YA es valido")
    print(f"   PROVED NO existe para ese COD           = {r[2]}  <-- el bloque lo cambiaria")
    print(f"   PROVED existe en PROVEEDOR              = {r[3]}")

    print("\n3) Poblacion A: ambas NULL, en servicios EST='A' -> cuantos COD unicos")
    r = q(con, """SELECT COUNT(*) lineas, COUNT(DISTINCT d.COD) cods,
                        COUNT(DISTINCT d.SER) servicios
                   FROM JAMAR.ST_DET d JOIN JAMAR.ST_ENC e ON e.SER=d.SER AND e.C_EMP=d.C_EMP
                   WHERE e.C_EMP=:e AND e.EST='A' AND d.PROVED IS NULL AND d.PROV_DESP IS NULL""", e=pais)[0]
    print(f"   lineas={r[0]}  codigos_distintos={r[1]}  servicios={r[2]}")

    print("\n4) Columnas DATE de ST_DET (para saber que servicios estan 'vivos'):")
    for x in q(con, """SELECT column_name, data_type FROM all_tab_columns
                       WHERE owner='JAMAR' AND table_name='ST_DET' AND data_type='DATE' ORDER BY column_id"""):
        print(f"      {x[0]}")

    print("\n5) Ultima actividad por linea (ST_DET): rango de fechas")
    try:
        for x in q(con, """SELECT TO_CHAR(MIN(FEC_COM),'YYYY-MM-DD'), TO_CHAR(MAX(FEC_COM),'YYYY-MM-DD'),
                                  COUNT(*) FROM JAMAR.ST_DET WHERE C_EMP=:e""", e=pais):
            print(f"      FEC_COM: min={x[0]} max={x[1]} (total={x[2]})")
    except Exception as e:
        print("      FEC_COM no existe:", str(e)[:70])
    con.close()
    print()
