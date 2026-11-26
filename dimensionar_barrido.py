"""Dimensiona el barrido de asignacion de proveedor en las 4 bases (JA/JP x prd/dev)."""
import json
import subprocess
import oracledb

oracledb.init_oracle_client(lib_dir=r"C:\instantclient_21_3")
SECRETS = {
    ("JA", "prd"): "JAMAR_DB_SEUS_DATABASE_PRD",
    ("JA", "dev"): "JAMAR_DB_SEUS_DATABASE_DEV",
    ("JP", "prd"): "JAMAR_DB_SEUS_DATABASE_PRD_JP",
    ("JP", "dev"): "JAMAR_DB_SEUS_DATABASE_DEV_JP",
}
MARCA = {"JA": "TORONTO", "JP": "KANDY"}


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
    print("=" * 100)
    print(f"{pais}/{amb}   host={cr['host']}")
    print("=" * 100)

    r = q(con, """
        SELECT
          (SELECT COUNT(*) FROM JAMAR.ST_ENC WHERE C_EMP=:e AND EST='A') serv_A,
          (SELECT COUNT(*) FROM JAMAR.ST_ENC WHERE C_EMP=:e AND EST='C') serv_C,
          (SELECT COUNT(*) FROM JAMAR.ST_ENC WHERE C_EMP=:e AND EST IS NULL) serv_null,
          (SELECT COUNT(DISTINCT d.SER) FROM JAMAR.ST_DET d JOIN JAMAR.ST_ENC e
             ON e.SER=d.SER AND e.C_EMP=d.C_EMP
           WHERE e.C_EMP=:e AND e.EST='A' AND (d.PROVED IS NULL OR d.PROV_DESP IS NULL)) serv_A_con_pend,
          (SELECT COUNT(*) FROM JAMAR.ST_DET d JOIN JAMAR.ST_ENC e
             ON e.SER=d.SER AND e.C_EMP=d.C_EMP
           WHERE e.C_EMP=:e AND e.EST='A' AND (d.PROVED IS NULL OR d.PROV_DESP IS NULL)) lineas,
          (SELECT COUNT(*) FROM JAMAR.ST_DET d JOIN JAMAR.ST_ENC e
             ON e.SER=d.SER AND e.C_EMP=d.C_EMP
           WHERE e.C_EMP=:e AND e.EST='A' AND d.PROVED IS NULL AND d.PROV_DESP IS NULL) ambos_null,
          (SELECT COUNT(*) FROM JAMAR.ST_DET d JOIN JAMAR.ST_ENC e
             ON e.SER=d.SER AND e.C_EMP=d.C_EMP
           WHERE e.C_EMP=:e AND e.EST='A' AND d.PROVED IS NOT NULL AND d.PROV_DESP IS NULL) reasignar,
          (SELECT COUNT(*) FROM JAMAR.ST_DET d JOIN JAMAR.ST_ENC e
             ON e.SER=d.SER AND e.C_EMP=d.C_EMP
           WHERE e.C_EMP=:e AND e.EST='C' AND (d.PROVED IS NULL OR d.PROV_DESP IS NULL)) lineas_est_C
        FROM dual
    """, e=pais)[0]
    print(f"  servicios EST='A'                 : {r[0]:>8}")
    print(f"  servicios EST='C' (cerrados)     : {r[1]:>8}")
    print(f"  servicios EST NULL                : {r[2]:>8}")
    print(f"  servicios 'A' con lineas pendientes: {r[3]:>7}")
    print(f"  LINEAS que tomaria el cursor      : {r[4]:>8}")
    print(f"     ambas NULL (asignacion real)   : {r[5]:>8}   <-- assignment segura")
    print(f"     PROVED puesto (REASIGNARIA)    : {r[6]:>8}   <-- riesgoso")
    print(f"  lineas pendientes en servicios 'C': {r[7]:>8}   (el bloque NO las toca)")

    # distribucion por rama sobre lineas con ambas NULL
    dist = q(con, """
        WITH d AS (
          SELECT DISTINCT dd.COD FROM JAMAR.ST_DET dd
          JOIN JAMAR.ST_ENC e ON e.SER=dd.SER AND e.C_EMP=dd.C_EMP
          WHERE e.C_EMP=:e AND e.EST='A' AND dd.PROVED IS NULL AND dd.PROV_DESP IS NULL)
        SELECT
          SUM(CASE WHEN EXISTS(SELECT 1 FROM JAMAR.PROV_ART p WHERE p.C_EMP=:e AND p.COD=d.COD) THEN 1 ELSE 0 END) rama_a,
          SUM(CASE WHEN NOT EXISTS(SELECT 1 FROM JAMAR.PROV_ART p WHERE p.C_EMP=:e AND p.COD=d.COD)
                    AND EXISTS(SELECT 1 FROM JAMAR.ARTICULO i JOIN JAMAR.PROV_ART p
                               ON p.C_EMP=i.C_EMP AND p.COD=i.COD
                               WHERE i.C_EMP=:e AND i.COD=d.COD
                                 AND TRIM(i.MARCA_PROD)=(SELECT TRIM(MARCA_PROD) FROM JAMAR.ARTICULO
                                                        WHERE C_EMP=:e AND COD=d.COD))
               THEN 1 ELSE 0 END) rama_b,
          SUM(CASE WHEN NOT EXISTS(SELECT 1 FROM JAMAR.PROV_ART p WHERE p.C_EMP=:e AND p.COD=d.COD)
                    AND NOT EXISTS(SELECT 1 FROM JAMAR.ARTICULO i JOIN JAMAR.PROV_ART p
                                   ON p.C_EMP=i.C_EMP AND p.COD=i.COD
                                   WHERE i.C_EMP=:e AND i.COD=d.COD
                                     AND TRIM(i.MARCA_PROD)=(SELECT TRIM(MARCA_PROD) FROM JAMAR.ARTICULO
                                                            WHERE C_EMP=:e AND COD=d.COD))
               THEN 1 ELSE 0 END) sin_proveedor,
          COUNT(*) total
        FROM d""", e=pais)[0]
    print(f"  DISTRIBUCION (codigos distintos con ambas NULL): total={dist[3]} "
          f"rama_a={dist[0]} rama_b={dist[1]} sin_proveedor_posible={dist[2]}")

    # proveedor de la marca por defecto disponible
    md = q(con, """SELECT COUNT(DISTINCT p.N_IDE) FROM JAMAR.ARTICULO i JOIN JAMAR.PROV_ART p
                   ON p.C_EMP=i.C_EMP AND p.COD=i.COD
                   WHERE i.C_EMP=:e AND TRIM(i.MARCA_PROD)=:m""", e=pais, m=MARCA[pais])[0][0]
    print(f"  proveedores disponibles para la marca por defecto '{MARCA[pais]}': {md}")

    # servicios 'A' con detalle reciente (actividad de los ultimos 30 dias)
    try:
        rec = q(con, """
            SELECT COUNT(DISTINCT d.SER) FROM JAMAR.ST_DET d JOIN JAMAR.ST_ENC e
              ON e.SER=d.SER AND e.C_EMP=d.C_EMP
             WHERE e.C_EMP=:e AND e.EST='A' AND d.FEC_COM >= TRUNC(SYSDATE)-30""", e=pais)[0][0]
        print(f"  servicios 'A' con FEC_COM en los ultimos 30 dias: {rec}")
    except Exception as e:
        print(f"  (FEC_COM no disponible: {str(e)[:60]})")
    print()
    con.close()
