-- ============================================================================
--  Variante SEGURA del bloque de asignacion de proveedor.
--  DIFFERENCIA UNICA respecto a asignar_proveedor.sql:
--    el cursor solo toma lineas con AMBOS campos vacios, para no pisar un
--    PROVED ya asignado:
--        original : AND (d.proved IS NULL OR d.prov_desp IS NULL)
--        seguro   : AND d.proved IS NULL AND d.prov_desp IS NULL
--  Todo lo demas (ramas a/b/c, INSERT en PROV_ART, UPDATE, COMMIT) es identico.
-- ============================================================================
DECLARE
  v_ser       st_enc.ser%TYPE := '&Ser';
  v_c_emp     st_enc.c_emp%TYPE;
  v_age       st_enc.age%TYPE;
  v_est       st_enc.est%TYPE;
  v_marca_def articulo.marca_prod%TYPE;
  v_marca     articulo.marca_prod%TYPE;
  v_nide      prov_art.n_ide%TYPE;

  CURSOR c_det IS
    SELECT ROWID rid, d.cod, d.proved, d.prov_desp
      FROM st_det d
     WHERE d.ser = v_ser
       AND d.proved IS NULL
       AND d.prov_desp IS NULL;

BEGIN

  -- 1. Validar que el servicio exista y esté en estado 'A'
  BEGIN
    SELECT s.c_emp, s.age, s.est
      INTO v_c_emp, v_age, v_est
      FROM st_enc s
     WHERE s.ser = v_ser;
  EXCEPTION
    WHEN NO_DATA_FOUND THEN
      DBMS_OUTPUT.PUT_LINE('El servicio ' || v_ser || ' no existe en ST_ENC.');
      RETURN;
  END;

  IF v_est != 'A' THEN
    DBMS_OUTPUT.PUT_LINE('El servicio ' || v_ser || ' no está en estado A (actual: ' || v_est || '). No se asigna proveedor.');
    RETURN;
  END IF;

  -- Marca por defecto según empresa (JP=Panamá, JA=Colombia)
  IF v_c_emp = 'JP' THEN
    v_marca_def := 'KANDY';
  ELSIF v_c_emp = 'JA' THEN
    v_marca_def := 'TORONTO';
  ELSE
    DBMS_OUTPUT.PUT_LINE('Empresa ' || v_c_emp || ' no reconocida (se esperaba JA o JP).');
    RETURN;
  END IF;

  FOR r IN c_det LOOP

    v_nide := NULL;

    BEGIN
      -- a. Camino feliz: proveedor directo del artículo
      SELECT n.n_ide
        INTO v_nide
        FROM prov_art n
       WHERE n.c_emp = v_c_emp
         AND n.cod   = r.cod
         AND ROWNUM = 1;

    EXCEPTION
      WHEN NO_DATA_FOUND THEN

        -- b. Buscar la marca del artículo
        BEGIN
          SELECT TRIM(i.marca_prod)
            INTO v_marca
            FROM articulo i
           WHERE i.c_emp = v_c_emp
             AND i.cod   = r.cod;
        EXCEPTION
          WHEN NO_DATA_FOUND THEN
            v_marca := NULL;
        END;

        v_nide := NULL;

        IF v_marca IS NOT NULL THEN
          BEGIN
            SELECT x.n_ide
              INTO v_nide
              FROM (
                     SELECT p.n_ide
                       FROM articulo i, prov_art p
                      WHERE i.c_emp = p.c_emp
                        AND i.cod   = p.cod
                        AND i.c_emp = v_c_emp
                        AND TRIM(i.marca_prod) = v_marca
                      ORDER BY p.fec_act DESC
                   ) x
             WHERE ROWNUM = 1;
          EXCEPTION
            WHEN NO_DATA_FOUND THEN
              v_nide := NULL;
          END;
        END IF;

        -- c. Fallback: marca por defecto
        IF v_nide IS NULL THEN
          SELECT x.n_ide
            INTO v_nide
            FROM (
                   SELECT p.n_ide
                     FROM articulo i, prov_art p
                    WHERE i.c_emp = p.c_emp
                      AND i.cod   = p.cod
                      AND i.c_emp = v_c_emp
                      AND TRIM(i.marca_prod) = v_marca_def
                    ORDER BY p.fec_act DESC
                 ) x
           WHERE ROWNUM = 1;
        END IF;

        -- Duplicar el registro PROV_ART encontrado, con el COD del artículo original
        INSERT INTO prov_art (c_emp, n_ide, cod, cos_lis, des_com1, des_com2, des_com3, des_com4,
                               cos_adi, padre, fec_act, cir, est, real, propio, cos_fte, costo_jp,
                               prov_export, coslis_export, porc_fte, porc_lis, porc_adic, version)
          SELECT p.c_emp, p.n_ide, r.cod, p.cos_lis, p.des_com1, p.des_com2, p.des_com3, p.des_com4,
                 p.cos_adi, p.padre, SYSDATE, p.cir, p.est, p.real, p.propio, p.cos_fte, p.costo_jp,
                 p.prov_export, p.coslis_export, p.porc_fte, p.porc_lis, p.porc_adic, p.version
            FROM prov_art p
           WHERE p.c_emp = v_c_emp
             AND p.n_ide = v_nide
             AND ROWNUM = 1;

        DBMS_OUTPUT.PUT_LINE('  COD ' || r.cod || ' -> se creó registro nuevo en PROV_ART con N_IDE ' || v_nide);

    END;

    -- Actualizar ST_DET con el proveedor asignado
    UPDATE st_det d
       SET d.proved    = v_nide,
           d.prov_desp = v_nide
     WHERE d.ROWID = r.rid;

    DBMS_OUTPUT.PUT_LINE('COD ' || r.cod || ' -> proveedor asignado: ' || NVL(v_nide,'SIN ASIGNAR'));

  END LOOP;

  COMMIT;
  DBMS_OUTPUT.PUT_LINE('Proceso de asignación de proveedor finalizado para el servicio ' || v_ser);

EXCEPTION
  WHEN OTHERS THEN
    ROLLBACK;
    DBMS_OUTPUT.PUT_LINE('Error general: ' || SQLERRM);
    RAISE;
END;
/
