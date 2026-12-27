/**
 * legacy_89 vs SwCoreHost + oracle 影子差分对账引擎（Shadow Differential Engine）。
 *
 * 严格区分四态结论：
 * - PASS     ：新旧链路在公差内完全等价；
 * - UPGRADED ：新链路修复了旧链路的已知退化（如 convexity=null -> 精确凹凸性、
 *              薄壁坍缩/破洞/过盈漏检、单位写入静默失效、方程锁死静默弹回）；
 * - DRIFT    ：几何/拓扑/凹凸性符号/回读值出现超出公差的真实漂移；
 * - BLOCKED  ：缺少必要输入或前置探活未满足。
 */

export const DIFF_STATUS = Object.freeze({
  PASS: 'PASS',
  UPGRADED: 'UPGRADED',
  DRIFT: 'DRIFT',
  BLOCKED: 'BLOCKED',
});

const DEFAULT_BREP_TOLERANCES = Object.freeze({
  planeNormalMinDot: 0.9999,
  straightDirMinAbsDot: 0.999,
  midPointMaxL2Mm: 0.05,
  circleDiameterMaxErrMm: 0.02,
});

const DEFAULT_GEOMETRY_TOLERANCES = Object.freeze({
  volumeRelTol: 0.01,
  bboxAbsTolMm: 0.5,
  surfaceAreaRelTol: 0.02,
});

function toFiniteNumber(v) {
  if (typeof v === 'number') return Number.isFinite(v) ? v : null;
  if (typeof v === 'string' && v.trim() !== '') {
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }
  return null;
}

function hasNonFiniteVec3(v) {
  if (!Array.isArray(v)) return false;
  if (v.length < 3) return true;
  return toFiniteNumber(v[0]) === null || toFiniteNumber(v[1]) === null || toFiniteNumber(v[2]) === null;
}

function normalizeVec3(v) {
  if (!Array.isArray(v) || v.length < 3) return null;
  const x = toFiniteNumber(v[0]);
  const y = toFiniteNumber(v[1]);
  const z = toFiniteNumber(v[2]);
  if (x === null || y === null || z === null) return null;
  const n = Math.hypot(x, y, z);
  if (!Number.isFinite(n) || n < 1e-12) return null;
  return [x / n, y / n, z / n];
}

function dot3(a, b) {
  return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
}

function l2Dist3(a, b) {
  if (!Array.isArray(a) || !Array.isArray(b) || a.length < 3 || b.length < 3) return null;
  const ax = toFiniteNumber(a[0]);
  const ay = toFiniteNumber(a[1]);
  const az = toFiniteNumber(a[2]);
  const bx = toFiniteNumber(b[0]);
  const by = toFiniteNumber(b[1]);
  const bz = toFiniteNumber(b[2]);
  if (ax === null || ay === null || az === null || bx === null || by === null || bz === null) {
    return Number.NaN;
  }
  const dist = Math.hypot(ax - bx, ay - by, az - bz);
  return Number.isFinite(dist) ? dist : Number.NaN;
}

function faceKey(f, fallbackIdx) {
  if (f?.face_id !== undefined && f?.face_id !== null) return String(f.face_id);
  if (f?.id !== undefined && f?.id !== null) return String(f.id);
  return String(fallbackIdx);
}

function edgeKey(e, fallbackIdx) {
  if (e?.edge_id !== undefined && e?.edge_id !== null) return String(e.edge_id);
  if (e?.index !== undefined && e?.index !== null) return String(e.index);
  if (e?.id !== undefined && e?.id !== null) return String(e.id);
  return String(fallbackIdx);
}

function aggregateStatus(diffs) {
  if (diffs.some((d) => d.kind === DIFF_STATUS.DRIFT)) return DIFF_STATUS.DRIFT;
  if (diffs.some((d) => d.kind === DIFF_STATUS.BLOCKED)) return DIFF_STATUS.BLOCKED;
  if (diffs.some((d) => d.kind === DIFF_STATUS.UPGRADED)) return DIFF_STATUS.UPGRADED;
  return DIFF_STATUS.PASS;
}

/**
 * 1. B-Rep 面与边拓扑、法向、直边方向、中点、圆直径与凹凸性对账。
 */
export function diffBrepAndEdges(legacyPayload, nativePayload, tolerances = {}) {
  if (!legacyPayload || !nativePayload || typeof legacyPayload !== 'object' || typeof nativePayload !== 'object') {
    return {
      status: DIFF_STATUS.BLOCKED,
      metrics: {},
      diffs: [{ kind: DIFF_STATUS.BLOCKED, code: 'MISSING_PAYLOAD', message: 'Both legacyPayload and nativePayload are required.' }],
    };
  }

  const tol = { ...DEFAULT_BREP_TOLERANCES, ...tolerances };
  const diffs = [];

  const legFaces = Array.isArray(legacyPayload.faces) ? legacyPayload.faces : [];
  const natFaces = Array.isArray(nativePayload.faces) ? nativePayload.faces : [];
  const legEdges = Array.isArray(legacyPayload.edges) ? legacyPayload.edges : [];
  const natEdges = Array.isArray(nativePayload.edges) ? nativePayload.edges : [];

  const legFaceCount = legacyPayload.face_count ?? legFaces.length;
  const natFaceCount = nativePayload.face_count ?? natFaces.length;
  const legEdgeCount = legacyPayload.edge_count ?? legEdges.length;
  const natEdgeCount = nativePayload.edge_count ?? natEdges.length;

  if (legFaceCount !== natFaceCount) {
    diffs.push({
      kind: DIFF_STATUS.DRIFT,
      code: 'FACE_COUNT_MISMATCH',
      legacy: legFaceCount,
      native: natFaceCount,
    });
  }
  if (legEdgeCount !== natEdgeCount) {
    diffs.push({
      kind: DIFF_STATUS.DRIFT,
      code: 'EDGE_COUNT_MISMATCH',
      legacy: legEdgeCount,
      native: natEdgeCount,
    });
  }

  // 面比对（平面外法向点积 >= 0.9999）
  const natFaceMap = new Map(natFaces.map((f, idx) => [faceKey(f, idx), f]));
  let comparedPlaneNormals = 0;
  let minPlaneNormalDot = 1.0;

  for (let i = 0; i < legFaces.length; i += 1) {
    const lf = legFaces[i];
    const fk = faceKey(lf, i);
    const nf = natFaceMap.get(fk);
    if (!nf) {
      diffs.push({ kind: DIFF_STATUS.DRIFT, code: 'MISSING_NATIVE_FACE', face_id: fk });
      continue;
    }
    const isPlane = (lf.surface_type === 'plane' || nf.surface_type === 'plane');
    if (isPlane) {
      const legInvalid = lf.normal != null && hasNonFiniteVec3(lf.normal);
      const natInvalid = nf.normal != null && hasNonFiniteVec3(nf.normal);
      if (legInvalid || natInvalid) {
        diffs.push({
          kind: DIFF_STATUS.DRIFT,
          code: 'PLANE_NORMAL_INVALID',
          face_id: fk,
          legacy: lf.normal ?? null,
          native: nf.normal ?? null,
        });
      } else {
        const ln = normalizeVec3(lf.normal);
        const nn = normalizeVec3(nf.normal);
        if (ln && nn) {
          const d = dot3(ln, nn);
          comparedPlaneNormals += 1;
          if (!Number.isFinite(d) || d < tol.planeNormalMinDot) {
            if (Number.isFinite(d) && d < minPlaneNormalDot) minPlaneNormalDot = d;
            diffs.push({
              kind: DIFF_STATUS.DRIFT,
              code: 'PLANE_NORMAL_DRIFT',
              face_id: fk,
              dot: Number.isFinite(d) ? Number(d.toFixed(6)) : null,
              threshold: tol.planeNormalMinDot,
              legacy: lf.normal,
              native: nf.normal,
            });
          } else if (d < minPlaneNormalDot) {
            minPlaneNormalDot = d;
          }
        } else if (ln && !nn) {
          diffs.push({
            kind: DIFF_STATUS.DRIFT,
            code: 'PLANE_NORMAL_INVALID_OR_ZERO',
            face_id: fk,
            legacy: lf.normal,
            native: nf.normal ?? null,
          });
        } else if (!ln && nn) {
          diffs.push({
            kind: DIFF_STATUS.UPGRADED,
            code: 'PLANE_NORMAL_RECOVERED',
            face_id: fk,
            native: nf.normal,
          });
        }
      }
    }
  }

  // 边比对（直边共线度、中点 L2、闭合圆直径、凹凸性 UPGRADED vs DRIFT）
  const natEdgeMap = new Map(natEdges.map((e, idx) => [edgeKey(e, idx), e]));
  let comparedStraightDirs = 0;
  let minStraightAbsDot = 1.0;
  let comparedMidPoints = 0;
  let maxMidPointErrMm = 0.0;
  let comparedCircleDias = 0;
  let maxCircleDiaErrMm = 0.0;
  let convexityUpgradedCount = 0;
  let convexityDriftCount = 0;
  let midPointUpgradedCount = 0;

  for (let i = 0; i < legEdges.length; i += 1) {
    const le = legEdges[i];
    const ek = edgeKey(le, i);
    const ne = natEdgeMap.get(ek);
    if (!ne) {
      diffs.push({ kind: DIFF_STATUS.DRIFT, code: 'MISSING_NATIVE_EDGE', edge_id: ek });
      continue;
    }

    // 直边 direction 共线度 >= 0.999
    const legDirInvalid = le.direction != null && hasNonFiniteVec3(le.direction);
    const natDirInvalid = ne.direction != null && hasNonFiniteVec3(ne.direction);
    if (legDirInvalid || natDirInvalid) {
      diffs.push({
        kind: DIFF_STATUS.DRIFT,
        code: 'STRAIGHT_EDGE_DIRECTION_INVALID',
        edge_id: ek,
        legacy: le.direction ?? null,
        native: ne.direction ?? null,
      });
    } else {
      const ld = normalizeVec3(le.direction);
      const nd = normalizeVec3(ne.direction);
      if (ld && nd) {
        const absDot = Math.abs(dot3(ld, nd));
        comparedStraightDirs += 1;
        if (!Number.isFinite(absDot) || absDot < tol.straightDirMinAbsDot) {
          if (Number.isFinite(absDot) && absDot < minStraightAbsDot) minStraightAbsDot = absDot;
          diffs.push({
            kind: DIFF_STATUS.DRIFT,
            code: 'STRAIGHT_EDGE_DIRECTION_DRIFT',
            edge_id: ek,
            abs_dot: Number.isFinite(absDot) ? Number(absDot.toFixed(6)) : null,
            threshold: tol.straightDirMinAbsDot,
            legacy: le.direction,
            native: ne.direction,
          });
        } else if (absDot < minStraightAbsDot) {
          minStraightAbsDot = absDot;
        }
      } else if (ld && !nd) {
        diffs.push({
          kind: DIFF_STATUS.DRIFT,
          code: 'STRAIGHT_EDGE_DIRECTION_INVALID_OR_ZERO',
          edge_id: ek,
          legacy: le.direction,
          native: ne.direction ?? null,
        });
      }
    }

    // mid_point_mm L2 误差 <= 0.05 mm
    const legMidInvalid = le.mid_point_mm != null && hasNonFiniteVec3(le.mid_point_mm);
    const natMidInvalid = ne.mid_point_mm != null && hasNonFiniteVec3(ne.mid_point_mm);
    if (legMidInvalid || natMidInvalid) {
      diffs.push({
        kind: DIFF_STATUS.DRIFT,
        code: 'EDGE_MIDPOINT_INVALID',
        edge_id: ek,
        legacy: le.mid_point_mm ?? null,
        native: ne.mid_point_mm ?? null,
      });
    } else if (Array.isArray(le.mid_point_mm) && Array.isArray(ne.mid_point_mm)) {
      const err = l2Dist3(le.mid_point_mm, ne.mid_point_mm);
      if (err === null || !Number.isFinite(err)) {
        diffs.push({
          kind: DIFF_STATUS.DRIFT,
          code: 'EDGE_MIDPOINT_INVALID',
          edge_id: ek,
          legacy: le.mid_point_mm,
          native: ne.mid_point_mm,
        });
      } else {
        comparedMidPoints += 1;
        if (err > maxMidPointErrMm) maxMidPointErrMm = err;
        if (err > tol.midPointMaxL2Mm) {
          diffs.push({
            kind: DIFF_STATUS.DRIFT,
            code: 'EDGE_MIDPOINT_DRIFT',
            edge_id: ek,
            l2_err_mm: Number(err.toFixed(5)),
            threshold_mm: tol.midPointMaxL2Mm,
            legacy: le.mid_point_mm,
            native: ne.mid_point_mm,
          });
        }
      }
    } else if (le.mid_point_mm == null && Array.isArray(ne.mid_point_mm)) {
      midPointUpgradedCount += 1;
      diffs.push({
        kind: DIFF_STATUS.UPGRADED,
        code: 'EDGE_MIDPOINT_RECOVERED',
        edge_id: ek,
        native: ne.mid_point_mm,
      });
    }

    // 闭合圆 diameter_mm 误差 <= 0.02 mm
    const isCircle = Boolean(le.is_circle || ne.is_circle);
    if (isCircle) {
      const legHasDia = le.diameter_mm !== undefined && le.diameter_mm !== null;
      const natHasDia = ne.diameter_mm !== undefined && ne.diameter_mm !== null;
      const legDia = legHasDia ? toFiniteNumber(le.diameter_mm) : null;
      const natDia = natHasDia ? toFiniteNumber(ne.diameter_mm) : null;
      if ((legHasDia && legDia === null) || (natHasDia && natDia === null)) {
        diffs.push({
          kind: DIFF_STATUS.DRIFT,
          code: 'CIRCLE_DIAMETER_INVALID',
          edge_id: ek,
          legacy: le.diameter_mm ?? null,
          native: ne.diameter_mm ?? null,
        });
      } else if (legDia !== null && natDia !== null) {
        const diaErr = Math.abs(legDia - natDia);
        comparedCircleDias += 1;
        if (!Number.isFinite(diaErr) || diaErr > tol.circleDiameterMaxErrMm) {
          if (Number.isFinite(diaErr) && diaErr > maxCircleDiaErrMm) maxCircleDiaErrMm = diaErr;
          diffs.push({
            kind: DIFF_STATUS.DRIFT,
            code: 'CIRCLE_DIAMETER_DRIFT',
            edge_id: ek,
            err_mm: Number.isFinite(diaErr) ? Number(diaErr.toFixed(5)) : null,
            threshold_mm: tol.circleDiameterMaxErrMm,
            legacy: le.diameter_mm,
            native: ne.diameter_mm,
          });
        } else if (diaErr > maxCircleDiaErrMm) {
          maxCircleDiaErrMm = diaErr;
        }
      }
    }

    // 凹凸性：旧 null -> 新 convex/concave 为 UPGRADED；双方均有值且相反为 DRIFT
    const lc = le.convexity ?? null;
    const nc = ne.convexity ?? null;
    if (lc === null && (nc === 'convex' || nc === 'concave')) {
      convexityUpgradedCount += 1;
      diffs.push({
        kind: DIFF_STATUS.UPGRADED,
        code: 'CONVEXITY_UPGRADED_FROM_NULL',
        edge_id: ek,
        legacy: null,
        native: nc,
      });
    } else if (lc !== null && nc !== null && lc !== nc) {
      convexityDriftCount += 1;
      diffs.push({
        kind: DIFF_STATUS.DRIFT,
        code: 'CONVEXITY_SIGN_FLIP',
        edge_id: ek,
        legacy: lc,
        native: nc,
      });
    } else if (lc !== null && nc === null) {
      convexityDriftCount += 1;
      diffs.push({
        kind: DIFF_STATUS.DRIFT,
        code: 'CONVEXITY_REGRESSED_TO_NULL',
        edge_id: ek,
        legacy: lc,
        native: null,
      });
    }
  }

  return {
    status: aggregateStatus(diffs),
    metrics: {
      legacy_face_count: legFaceCount,
      native_face_count: natFaceCount,
      legacy_edge_count: legEdgeCount,
      native_edge_count: natEdgeCount,
      compared_plane_normals: comparedPlaneNormals,
      min_plane_normal_dot: Number(minPlaneNormalDot.toFixed(6)),
      compared_straight_dirs: comparedStraightDirs,
      min_straight_abs_dot: Number(minStraightAbsDot.toFixed(6)),
      compared_mid_points: comparedMidPoints,
      max_mid_point_err_mm: Number(maxMidPointErrMm.toFixed(5)),
      compared_circle_diameters: comparedCircleDias,
      max_circle_diameter_err_mm: Number(maxCircleDiaErrMm.toFixed(5)),
      convexity_upgraded_count: convexityUpgradedCount,
      convexity_drift_count: convexityDriftCount,
      mid_point_upgraded_count: midPointUpgradedCount,
    },
    diffs,
  };
}

/**
 * 2. 质量属性与几何预言机指标对账（体积 <= 1.0%、包围盒 <= 0.5 mm、伪合格件拦截识别为 UPGRADED）。
 */
export function diffGeometryMetrics(legacyMassProps, oracleMetrics, tolerances = {}) {
  if (!legacyMassProps || !oracleMetrics || typeof legacyMassProps !== 'object' || typeof oracleMetrics !== 'object') {
    return {
      status: DIFF_STATUS.BLOCKED,
      metrics: {},
      diffs: [{ kind: DIFF_STATUS.BLOCKED, code: 'MISSING_METRICS', message: 'Both legacyMassProps and oracleMetrics are required.' }],
    };
  }

  const tol = { ...DEFAULT_GEOMETRY_TOLERANCES, ...tolerances };
  const diffs = [];

  const om = oracleMetrics.metrics && typeof oracleMetrics.metrics === 'object' ? oracleMetrics.metrics : oracleMetrics;
  const oracleViolations = Array.isArray(oracleMetrics.violations) ? oracleMetrics.violations : [];
  const oracleWarnings = Array.isArray(oracleMetrics.warnings) ? oracleMetrics.warnings : (Array.isArray(om.warnings) ? om.warnings : []);

  const legHasVol = legacyMassProps.volume_mm3 !== undefined && legacyMassProps.volume_mm3 !== null;
  const legVol = legHasVol ? toFiniteNumber(legacyMassProps.volume_mm3) : null;
  const legacyPassedByVolumeOnly = (legacyMassProps.status === 'ok' || legacyMassProps.ok === true)
    && legVol !== null
    && Number.isFinite(legVol)
    && legVol > 0
    && legacyMassProps.defect_flagged !== true;

  // 检测预言机是否捕获了旧链路仅靠 volume > 0 放行的真实缺陷（薄壁坍缩 / 破洞非水密 / 装配过盈）
  const hasThinWallViolation = oracleViolations.some((v) => v.code === 'THIN_WALL_VIOLATION');
  const isNonWatertight = om.is_watertight === false;
  const hasInterference = om.interference_detected === true || oracleMetrics.interference_detected === true;

  if (legacyPassedByVolumeOnly && (hasThinWallViolation || isNonWatertight || hasInterference)) {
    const detectedReasons = [];
    if (hasThinWallViolation) detectedReasons.push('thin_wall_collapse');
    if (isNonWatertight) detectedReasons.push('non_watertight_open_mesh');
    if (hasInterference) detectedReasons.push('assembly_interference');
    diffs.push({
      kind: DIFF_STATUS.UPGRADED,
      code: 'ORACLE_CAUGHT_FALSE_GREEN_DEFECT',
      reasons: detectedReasons,
      legacy_volume_mm3: legVol,
      oracle_status: oracleMetrics.status || 'fail',
      oracle_violations: oracleViolations,
      oracle_warnings: oracleWarnings,
    });
  }

  // 体积相对误差 <= 1.0%（任何 NaN/Infinity 均强制判 DRIFT）
  let volumeRelErrPct = null;
  const oraHasVol = om.volume_mm3 !== undefined && om.volume_mm3 !== null;
  const oraVol = oraHasVol ? toFiniteNumber(om.volume_mm3) : null;
  if ((legHasVol && legVol === null) || (oraHasVol && oraVol === null)) {
    diffs.push({
      kind: DIFF_STATUS.DRIFT,
      code: 'VOLUME_INVALID',
      legacy_volume_mm3: legacyMassProps.volume_mm3 ?? null,
      oracle_volume_mm3: om.volume_mm3 ?? null,
    });
  } else if (legVol !== null && oraVol !== null && Math.abs(legVol) > 1e-9) {
    const relErr = Math.abs(oraVol - legVol) / Math.abs(legVol);
    if (!Number.isFinite(relErr) || relErr > tol.volumeRelTol) {
      volumeRelErrPct = Number.isFinite(relErr) ? Number((relErr * 100).toFixed(4)) : null;
      diffs.push({
        kind: DIFF_STATUS.DRIFT,
        code: 'VOLUME_DRIFT',
        legacy_volume_mm3: legVol,
        oracle_volume_mm3: oraVol,
        rel_err_pct: volumeRelErrPct,
        threshold_pct: Number((tol.volumeRelTol * 100).toFixed(2)),
      });
    } else {
      volumeRelErrPct = Number((relErr * 100).toFixed(4));
    }
  }

  // 包围盒三轴绝对误差 <= 0.5 mm（任何非有限分量均强制判 DRIFT）
  const legBbox = Array.isArray(legacyMassProps.bbox_size_mm)
    ? legacyMassProps.bbox_size_mm
    : (legacyMassProps.envelope_mm
      ? [legacyMassProps.envelope_mm.length, legacyMassProps.envelope_mm.width, legacyMassProps.envelope_mm.height]
      : null);
  const oraBbox = Array.isArray(om.bbox_mm?.size)
    ? om.bbox_mm.size
    : (Array.isArray(om.bbox_size_mm) ? om.bbox_size_mm : null);

  let maxBboxErrMm = null;
  const legBboxInvalid = legBbox !== null && (legBbox.length !== 3 || legBbox.some((v) => toFiniteNumber(v) === null));
  const oraBboxInvalid = oraBbox !== null && (oraBbox.length !== 3 || oraBbox.some((v) => toFiniteNumber(v) === null));
  if (legBboxInvalid || oraBboxInvalid) {
    diffs.push({
      kind: DIFF_STATUS.DRIFT,
      code: 'BBOX_INVALID',
      legacy_bbox_mm: legBbox,
      oracle_bbox_mm: oraBbox,
    });
  } else if (legBbox && oraBbox && legBbox.length === 3 && oraBbox.length === 3) {
    const errs = [0, 1, 2].map((k) => Math.abs(toFiniteNumber(oraBbox[k]) - toFiniteNumber(legBbox[k])));
    const rawMaxErr = Math.max(...errs);
    if (!Number.isFinite(rawMaxErr)) {
      diffs.push({
        kind: DIFF_STATUS.DRIFT,
        code: 'BBOX_INVALID',
        legacy_bbox_mm: legBbox,
        oracle_bbox_mm: oraBbox,
      });
    } else {
      maxBboxErrMm = Number(rawMaxErr.toFixed(4));
      if (maxBboxErrMm > tol.bboxAbsTolMm) {
        diffs.push({
          kind: DIFF_STATUS.DRIFT,
          code: 'BBOX_DRIFT',
          legacy_bbox_mm: legBbox,
          oracle_bbox_mm: oraBbox,
          max_axis_err_mm: maxBboxErrMm,
          threshold_mm: tol.bboxAbsTolMm,
        });
      }
    }
  }

  // 实体数与水密状态显式比对（当旧链路明确提供了 solid_body_count / is_watertight 时）
  if (
    legacyMassProps.solid_body_count !== undefined
    && om.solid_body_count !== undefined
    && legacyMassProps.solid_body_count !== om.solid_body_count
  ) {
    diffs.push({
      kind: DIFF_STATUS.DRIFT,
      code: 'BODY_COUNT_MISMATCH',
      legacy: legacyMassProps.solid_body_count,
      oracle: om.solid_body_count,
    });
  }

  return {
    status: aggregateStatus(diffs),
    metrics: {
      legacy_volume_mm3: legVol,
      oracle_volume_mm3: oraVol,
      volume_rel_err_pct: volumeRelErrPct,
      max_bbox_err_mm: maxBboxErrMm,
      oracle_is_watertight: om.is_watertight ?? null,
      oracle_min_wall_thickness_mm: om.min_wall_thickness_mm ?? null,
      oracle_violation_count: oracleViolations.length,
    },
    diffs,
  };
}

function parseRequestedUnits(legacyResult, nativeResult) {
  const req = { ...(legacyResult?.requested || {}), ...(nativeResult?.requested || {}) };
  if (Array.isArray(legacyResult?.changes_applied)) {
    for (const item of legacyResult.changes_applied) {
      const m = /^(\w+)\s*->\s*(.+)$/.exec(String(item).trim());
      if (!m) continue;
      const key = m[1];
      const rawVal = m[2].trim();
      if (req[key] === undefined) {
        req[key] = key === 'decimals' ? Number(rawVal) : rawVal;
      }
    }
  }
  return req;
}

/**
 * 3. 文档单位写入与回读一致性对账（检出旧链路“报 ok 但回读纹丝不动”的静默失效）。
 */
export function diffDocumentUnits(legacyResult, nativeResult) {
  if (!legacyResult || !nativeResult || typeof legacyResult !== 'object' || typeof nativeResult !== 'object') {
    return {
      status: DIFF_STATUS.BLOCKED,
      metrics: {},
      diffs: [{ kind: DIFF_STATUS.BLOCKED, code: 'MISSING_UNITS_PAYLOAD', message: 'Both legacyResult and nativeResult are required.' }],
    };
  }

  const diffs = [];
  const requested = parseRequestedUnits(legacyResult, nativeResult);
  const legAfter = legacyResult.units_after || legacyResult.after || {};
  const natAfter = nativeResult.after || nativeResult.units_after || {};

  const reqKeys = Object.keys(requested).filter((k) => requested[k] !== null && requested[k] !== undefined);
  const legacyMismatches = [];
  const nativeMismatches = [];

  for (const k of reqKeys) {
    if (legAfter[k] !== requested[k]) {
      legacyMismatches.push({ field: k, expected: requested[k], actual: legAfter[k] ?? null });
    }
    if (natAfter[k] !== requested[k]) {
      nativeMismatches.push({ field: k, expected: requested[k], actual: natAfter[k] ?? null });
    }
  }

  const legacyClaimedOk = legacyResult.status === 'ok' || legacyResult.ok === true;
  const legacySilentFailure = legacyClaimedOk && reqKeys.length > 0 && legacyMismatches.length > 0;
  const nativeReportedMismatches = Array.isArray(nativeResult.mismatches) ? nativeResult.mismatches : [];
  const nativeEffective = nativeResult.ok === true && nativeMismatches.length === 0 && nativeReportedMismatches.length === 0;

  if (nativeMismatches.length > 0 || (reqKeys.length > 0 && !nativeEffective)) {
    diffs.push({
      kind: DIFF_STATUS.DRIFT,
      code: 'NATIVE_UNITS_READBACK_MISMATCH',
      requested,
      native_after: natAfter,
      mismatches: nativeMismatches.length > 0 ? nativeMismatches : nativeReportedMismatches,
    });
  } else if (legacySilentFailure && nativeEffective) {
    diffs.push({
      kind: DIFF_STATUS.UPGRADED,
      code: 'LEGACY_SILENT_UNIT_FAILURE_FIXED',
      requested,
      legacy_after: legAfter,
      native_after: natAfter,
      legacy_mismatches: legacyMismatches,
    });
  } else if (reqKeys.length === 0) {
    // 纯读取对账：直接比对 linear_unit / angular_unit / decimals
    for (const k of ['linear_unit', 'angular_unit', 'decimals']) {
      if (legAfter[k] !== undefined && natAfter[k] !== undefined && legAfter[k] !== natAfter[k]) {
        diffs.push({
          kind: DIFF_STATUS.DRIFT,
          code: 'UNITS_READ_MISMATCH',
          field: k,
          legacy: legAfter[k],
          native: natAfter[k],
        });
      }
    }
  }

  return {
    status: aggregateStatus(diffs),
    metrics: {
      requested,
      legacy_silent_failure: legacySilentFailure,
      native_effective: nativeEffective,
      legacy_mismatch_count: legacyMismatches.length,
      native_mismatch_count: nativeMismatches.length,
    },
    diffs,
  };
}

/**
 * 4. 聚合全部影子差分用例并生成机读 JSON + 人类可读 Markdown 报告。
 */
export function summarizeShadowReport(caseResults = []) {
  const counts = {
    PASS: 0,
    UPGRADED: 0,
    DRIFT: 0,
    BLOCKED: 0,
  };
  for (const item of caseResults) {
    const st = item?.status;
    if (Object.prototype.hasOwnProperty.call(counts, st)) {
      counts[st] += 1;
    } else {
      counts.BLOCKED += 1;
    }
  }

  const total = caseResults.length;
  const cleanCount = counts.PASS + counts.UPGRADED;
  const verdict = counts.DRIFT > 0
    ? 'DRIFT_DETECTED'
    : (counts.BLOCKED > 0 ? 'BLOCKED' : 'CLEAN');

  const lines = [
    '# Shadow Differential Reconciliation Report',
    '',
    `- Total cases: **${total}** | PASS: **${counts.PASS}** | UPGRADED: **${counts.UPGRADED}** | DRIFT: **${counts.DRIFT}** | BLOCKED: **${counts.BLOCKED}**`,
    `- Overall verdict: **${verdict}**`,
    '',
    '| Case ID | Domain | Status | Key Evidence |',
    '|---|---|---|---|',
  ];

  for (const c of caseResults) {
    const id = c.id || 'unknown';
    const domain = c.domain || '-';
    const status = c.status || 'BLOCKED';
    const evidence = c.summary || (c.diffs?.[0]?.code ?? 'aligned within tolerances');
    lines.push(`| ${id} | ${domain} | **${status}** | ${String(evidence).replace(/\|/g, '\\|')} |`);
  }

  return {
    total,
    counts,
    pass_count: counts.PASS,
    upgraded_count: counts.UPGRADED,
    drift_count: counts.DRIFT,
    blocked_count: counts.BLOCKED,
    clean_rate: total > 0 ? Number((cleanCount / total).toFixed(4)) : 0,
    verdict,
    cases: caseResults,
    markdown: `${lines.join('\n')}\n`,
  };
}
