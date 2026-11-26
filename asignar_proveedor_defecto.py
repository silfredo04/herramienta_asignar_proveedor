"""
asignar_proveedor_defecto.py -- Asigna el proveedor PREDETERMINADO (rama c del bloque)
a lineas ST_DET sin proveedor, cuando el proveedor que resuelve el bloque no es usable
(p. ej. PROV_ART con N_IDE de 16 caracteres y ST_DET.PROVED admite 12 -> ORA-12899).

QUE HACE
  UPDATE ST_DET SET PROVED = PROV_DESP = <proveedor defecto> para las lineas del/los
  servicio(s) indicados con PROVED y PROV_DESP ambos NULL y ST_DET en servicio EST='A'.
  No crea ni modifica PROV_ART. Guarda snapshot JSON en snapshots\ antes de escribir.

DEFECTOS: JP = 6179418500 (NOVA FURNITURE, marca KANDY) | JA = pasar --proveedor.

USO
  python proveedores\asignar_proveedor_defecto.py --pais JP --ser "1055340,1055712"
  python proveedores\asignar_proveedor_defecto.py --pais JP --ser "1055340,1055712" --ejecutar
"""
import argparse
import datetime
import json
import os
import sys

from conectar import connect

DEFECTO = {"JP": "6179418500"}
SNAP_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "snapshots")


def main():
    ap = argparse.ArgumentParser(description="Asigna el proveedor predeterminado")
    ap.add_argument("--pais", required=True, choices=["JA", "JP"])
    ap.add_argument("--ambiente", "--amb", default="prd", choices=["prd", "dev"])
    ap.add_argument("--ser", required=True, help="servicios separados por coma")
    ap.add_argument("--proveedor", help="N_IDE a asignar (default segun pais)")
    ap.add_argument("--ejecutar", action="store_true")
    a = ap.parse_args()

    prov = a.proveedor or DEFECTO.get(a.pais)
    if not prov:
        sys.exit("Indique --proveedor (no hay defecto para este pais).")
    if len(prov) > 12:
        sys.exit(f"Proveedor '{prov}' excede 12 caracteres (limite de ST_DET.PROVED).")
    sers = [int(s) for s in a.ser.replace(" ", "").split(",") if s]

    con, _, _ = connect(a.pais, a.ambiente)
    cur = con.cursor()
    print(f"### {a.pais} {a.ambiente} | proveedor={prov} | servicios={sers} | "
          f"{'EJECUTAR' if a.ejecutar else 'SIMULACION'}")

    cur.execute("SELECT 1 FROM prov_art WHERE n_ide = :p AND ROWNUM = 1", p=prov)
    if not cur.fetchone():
        sys.exit(f"El proveedor {prov} no existe en PROV_ART: no se asigna.")

    filas = []
    for s in sers:
        cur.execute("SELECT est FROM st_enc WHERE ser = :s", s=s)
        r = cur.fetchone()
        if not r or r[0] != "A":
            print(f"  ALERTA servicio {s}: {'no existe' if not r else 'EST=' + str(r[0])} -> se omite")
            continue
        cur.execute("""SELECT ROWID, csc, cod, proved, prov_desp FROM st_det
                        WHERE ser = :s AND proved IS NULL AND prov_desp IS NULL""", s=s)
        for rid, csc, cod, pv, pd in cur.fetchall():
            filas.append({"rowid": rid, "ser": s, "csc": csc, "cod": cod, "proved": pv, "prov_desp": pd})
            print(f"  servicio {s} CSC={csc} COD={cod}: (vacio) -> {prov}")

    if not filas:
        print("Nada que asignar.")
        return
    if not a.ejecutar:
        print("\n(simulacion - usa --ejecutar para aplicar)")
        return

    os.makedirs(SNAP_DIR, exist_ok=True)
    snap = os.path.join(SNAP_DIR, f"snap_{a.pais}_defecto_{datetime.datetime.now():%Y%m%d_%H%M%S}.json")
    with open(snap, "w", encoding="utf-8") as f:
        json.dump({"proveedor": prov, "lineas": filas}, f, ensure_ascii=False, indent=2)
    print(f"snapshot: {snap}")

    for fl in filas:
        cur.execute("""UPDATE st_det SET proved = :p, prov_desp = :p
                        WHERE ROWID = :r AND proved IS NULL AND prov_desp IS NULL""",
                    p=prov, r=fl["rowid"])
        con.commit()
    for fl in filas:
        cur.execute("SELECT proved, prov_desp FROM st_det WHERE ser=:s AND csc=:c", s=fl["ser"], c=fl["csc"])
        print(f"  verif servicio {fl['ser']} CSC={fl['csc']}: PROVED/PROV_DESP = {cur.fetchone()}")


if __name__ == "__main__":
    main()
