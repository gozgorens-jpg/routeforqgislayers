from qgis.core import (
    QgsProject, QgsVectorLayer, QgsGeometry, QgsFeature, QgsField, QgsFields,
    QgsPointXY, QgsDistanceArea, QgsWkbTypes
)
import processing
from PyQt5.QtCore import QVariant

# ----------------------------
# AYARLAR (metre)
# ----------------------------
MIN_DIST_M       = 1000   # tüm noktaların birbirine min uzaklığı
AVOID_DIST_M     = 2000   #tehlikeli bölgeye güvenli bölge arasında min uzaklık
BUFFER_CHECK_M   = 1000   # evacuation location için max uzaklık

GATHER_BUFFER_M  = 1000   # Tehlikeli noktanın çevresinde toplanma noktası arama buffer'ı

# ----------------------------
# Mesafe hesabı - metre
# ----------------------------
dist = QgsDistanceArea()
dist.setEllipsoid('WGS84')

def distance_m(p1: QgsPointXY, p2: QgsPointXY, crs):
    dist.setSourceCrs(crs, QgsProject.instance().transformContext())
    return dist.measureLine(p1, p2)

def buffer_geom_from_point(point: QgsPointXY, buffer_m: float, crs):
    point_geom = QgsGeometry.fromPointXY(point)
    if crs.isGeographic():
        buffer_degrees = buffer_m / 111000.0
        return point_geom.buffer(buffer_degrees, 16)
    else:
        return point_geom.buffer(buffer_m, 16)

def is_safe_from_flood(point, flood_geom, buffer_m, crs):
    buffered = buffer_geom_from_point(point, buffer_m, crs)
    return not buffered.intersects(flood_geom)

def pick_quadrants(candidates, k, crs, min_dist_m, avoid_points=None, avoid_dist_m=0,
                   flood_geom=None, buffer_check_m=0):
    avoid_points = avoid_points or []

    xs = [c['point'].x() for c in candidates]
    ys = [c['point'].y() for c in candidates]
    if not xs or not ys:
        return []

    minx, maxx = min(xs), max(xs)
    miny, maxy = min(ys), max(ys)
    midx = (minx + maxx) / 2.0
    midy = (miny + maxy) / 2.0

    def quad(p: QgsPointXY):
        east = p.x() >= midx
        north = p.y() >= midy
        if north and not east: return "NW"
        if north and east:     return "NE"
        if (not north) and (not east): return "SW"
        return "SE"

    buckets = {"NW": [], "NE": [], "SW": [], "SE": []}
    for c in candidates:
        buckets[quad(c['point'])].append(c)

    selected = []

    for q in ["NW", "NE", "SW", "SE"]:
        for c in buckets[q]:
            p = c['point']

            if flood_geom and buffer_check_m > 0:
                if not is_safe_from_flood(p, flood_geom, buffer_check_m, crs):
                    continue

            ok_avoid = True
            if avoid_dist_m > 0 and avoid_points:
                for ap in avoid_points:
                    if distance_m(p, ap['point'], crs) < avoid_dist_m:
                        ok_avoid = False
                        break
            if not ok_avoid:
                continue

            ok = True
            for s in selected:
                if distance_m(p, s['point'], crs) < min_dist_m:
                    ok = False
                    break
            if not ok:
                continue

            selected.append(c)
            break

        if len(selected) == k:
            return selected

    if len(selected) < k:
        for c in candidates:
            if c in selected:
                continue
            p = c['point']

            if flood_geom and buffer_check_m > 0:
                if not is_safe_from_flood(p, flood_geom, buffer_check_m, crs):
                    continue

            ok_avoid = True
            if avoid_dist_m > 0 and avoid_points:
                for ap in avoid_points:
                    if distance_m(p, ap['point'], crs) < avoid_dist_m:
                        ok_avoid = False
                        break
            if not ok_avoid:
                continue

            ok = True
            for s in selected:
                if distance_m(p, s['point'], crs) < min_dist_m:
                    ok = False
                    break
            if not ok:
                continue

            selected.append(c)
            if len(selected) == k:
                break

    if len(selected) < k and min_dist_m > 0:
        threshold = min_dist_m
        while len(selected) < k and threshold > 0:
            threshold *= 0.8
            for c in candidates:
                if c in selected:
                    continue
                p = c['point']

                if flood_geom and buffer_check_m > 0:
                    if not is_safe_from_flood(p, flood_geom, buffer_check_m, crs):
                        continue

                ok_avoid = True
                if avoid_dist_m > 0 and avoid_points:
                    for ap in avoid_points:
                        if distance_m(p, ap['point'], crs) < avoid_dist_m:
                            ok_avoid = False
                            break
                if not ok_avoid:
                    continue

                ok = True
                for s in selected:
                    if distance_m(p, s['point'], crs) < threshold:
                        ok = False
                        break
                if ok:
                    selected.append(c)
                if len(selected) == k:
                    break

    return selected[:k]

# ----------------------------------------------------------
# YENİ: Amenity geometrisinden sağlam nokta çıkarma (sürüm uyumlu)
# ----------------------------------------------------------
def geometry_to_pointxy(geom: QgsGeometry):
    """
    Geometri point/line/polygon fark etmeksizin tek bir temsil noktası döndürür.
    - point: kendisi
    - diğer: pointOnSurface() (varsa), yoksa centroid
    """
    if geom is None or geom.isEmpty():
        return None

    gtype = QgsWkbTypes.geometryType(geom.wkbType())

    # Point
    if gtype == QgsWkbTypes.PointGeometry:
        try:
            if geom.isMultipart():
                pts = geom.asMultiPoint()
                if not pts:
                    return None
                return QgsPointXY(pts[0].x(), pts[0].y())
            else:
                p = geom.asPoint()
                return QgsPointXY(p.x(), p.y())
        except Exception:
            pass

    # Line / Polygon / Unknown: pointOnSurface tercih
    try:
        pos = geom.pointOnSurface()
        if pos and not pos.isEmpty():
            p = pos.asPoint()
            return QgsPointXY(p.x(), p.y())
    except Exception:
        pass

    # Fallback: centroid
    try:
        c = geom.centroid()
        if c and not c.isEmpty():
            p = c.asPoint()
            return QgsPointXY(p.x(), p.y())
    except Exception:
        pass

    return None

# ----------------------------------------------------------
# YENİ: Tehlikeli nokta çevresinde toplanma noktası seçimi
# ----------------------------------------------------------
def find_gather_point_for_danger(danger_point: dict, amenity_layers: list, crs, buffer_m: float):
    dp = danger_point['point']
    buf = buffer_geom_from_point(dp, buffer_m, crs)

    best = None
    best_d = float("inf")

    for lyr in amenity_layers:
        if lyr is None:
            continue

        for f in lyr.getFeatures():
            g = f.geometry()
            ap = geometry_to_pointxy(g)
            if ap is None:
                continue

            # buffer içinde mi?
            if not buf.intersects(QgsGeometry.fromPointXY(ap)):
                continue

            d = distance_m(dp, ap, crs)
            if d < best_d:
                best_d = d
                best = {
                    'point': ap,
                    'dist_m': d,
                    'layer': lyr.name(),
                    'fid': f.id()
                }

    return best

def nearest_safe_point(from_point: QgsPointXY, safe_points: list, crs):
    best = None
    best_d = float("inf")
    for sp in safe_points:
        d = distance_m(from_point, sp['point'], crs)
        if d < best_d:
            best_d = d
            best = sp
    return best, best_d

def make_route(network_layer, start_pt: QgsPointXY, end_pt: QgsPointXY):
    start_str = f"{start_pt.x()},{start_pt.y()}"
    end_str   = f"{end_pt.x()},{end_pt.y()}"

    try:
        res = processing.run("native:shortestpathpointtopoint", {
            "INPUT": network_layer,
            "START_POINT": start_str,
            "END_POINT": end_str,
            "STRATEGY": 0,
            "OUTPUT": "memory:"
        })
        return res["OUTPUT"]
    except Exception:
        pass

    try:
        res = processing.run("qgis:shortestpathpointtopoint", {
            "INPUT": network_layer,
            "START_POINT": start_str,
            "END_POINT": end_str,
            "STRATEGY": 0,
            "DEFAULT_SPEED": 50,
            "TOLERANCE": 0,
            "OUTPUT": "memory:"
        })
        return res["OUTPUT"]
    except Exception as e:
        print("Rota üretilemedi:", e)
        return None

# ----------------------------
# KATMANLARI AL
# ----------------------------
project = QgsProject.instance()

building_layer  = project.mapLayersByName('building')[0]
flood_layer     = project.mapLayersByName('flood')[0]
nonflood_layer  = project.mapLayersByName('nonflood')[0]

park_layer      = project.mapLayersByName('leisure_park')[0] if project.mapLayersByName('leisure_park') else None
fire_layer      = project.mapLayersByName('amenity_fire_station')[0] if project.mapLayersByName('amenity_fire_station') else None
hospital_layer  = project.mapLayersByName('amenity_hospital')[0] if project.mapLayersByName('amenity_hospital') else None
amenity_layers  = [park_layer, fire_layer, hospital_layer]

highway_layer   = project.mapLayersByName('highway')[0] if project.mapLayersByName('highway') else None

print("Katmanlar yüklendi...")

crs = building_layer.crs()

# Flood union geometry
flood_union = QgsGeometry.unaryUnion([f.geometry() for f in flood_layer.getFeatures()])
print("Flood geometrisi hazırlandı...")

# Intersection: buildings ∩ flood
flood_intersect = processing.run("native:intersection", {
    'INPUT': building_layer,
    'OVERLAY': flood_layer,
    'INPUT_FIELDS': [],
    'OVERLAY_FIELDS': [],
    'OUTPUT': 'memory:'
})['OUTPUT']
print(f"Flood ile kesişen bina sayısı: {flood_intersect.featureCount()}")

# Intersection: buildings ∩ nonflood
nonflood_intersect = processing.run("native:intersection", {
    'INPUT': building_layer,
    'OVERLAY': nonflood_layer,
    'INPUT_FIELDS': [],
    'OVERLAY_FIELDS': [],
    'OUTPUT': 'memory:'
})['OUTPUT']
print(f"Non-flood ile kesişen bina sayısı: {nonflood_intersect.featureCount()}")

# Flood (danger) building list
flood_buildings = []
for feature in flood_intersect.getFeatures():
    geom = feature.geometry()
    attrs = feature.attributes()
    field_names = [field.name().lower() for field in feature.fields()]
    pop_value = 0

    for i, name in enumerate(field_names):
        if 'nuf' in name or 'pop' in name or 'nüfus' in name:
            pop_value = attrs[i] if attrs[i] else 0
            break

    if pop_value > 0:
        centroid = geom.centroid().asPoint()
        p = QgsPointXY(centroid.x(), centroid.y())
        flood_buildings.append({
            'point': p,
            'x': p.x(),
            'y': p.y(),
            'population': pop_value,
            'geometry': geom
        })

# Nonflood (safe) building list
safe_buildings = []
for feature in nonflood_intersect.getFeatures():
    geom = feature.geometry()
    attrs = feature.attributes()
    field_names = [field.name().lower() for field in feature.fields()]
    pop_value = 0

    for i, name in enumerate(field_names):
        if 'nuf' in name or 'pop' in name or 'nüfus' in name:
            pop_value = attrs[i] if attrs[i] else 0
            break

    if pop_value > 0:
        centroid = geom.centroid().asPoint()
        p = QgsPointXY(centroid.x(), centroid.y())
        safe_buildings.append({
            'point': p,
            'x': p.x(),
            'y': p.y(),
            'population': pop_value,
            'geometry': geom
        })

danger_candidates = sorted(flood_buildings, key=lambda x: x['population'], reverse=True)
safe_candidates   = sorted(safe_buildings,  key=lambda x: x['population'], reverse=True)

# Tehlikeli 4 nokta
dangerous_top4 = pick_quadrants(danger_candidates, 4, crs, MIN_DIST_M)

# Güvenli 4 nokta
safe_top4 = pick_quadrants(
    safe_candidates,
    4,
    crs,
    MIN_DIST_M,
    avoid_points=dangerous_top4,
    avoid_dist_m=AVOID_DIST_M,
    flood_geom=flood_union,
    buffer_check_m=BUFFER_CHECK_M
)

print("\n=== EN TEHLİKELİ 4 NOKTA ===")
for i, point in enumerate(dangerous_top4, 1):
    print(f"{i}. Nüfus: {point['population']}, X: {point['x']:.2f}, Y: {point['y']:.2f}")

print("\n=== EN GÜVENLİ 4 NOKTA ===")
for i, point in enumerate(safe_top4, 1):
    print(f"{i}. Nüfus: {point['population']}, X: {point['x']:.2f}, Y: {point['y']:.2f}")

# ----------------------------
# Danger & Safe katmanları
# ----------------------------
fields = QgsFields()
fields.append(QgsField('id', QVariant.Int))
fields.append(QgsField('nufus', QVariant.Int))
fields.append(QgsField('risk', QVariant.String))

dangerous_layer = QgsVectorLayer('Point?crs=' + building_layer.crs().authid(),
                                 'Tehlikeli_Noktalar', 'memory')
dangerous_provider = dangerous_layer.dataProvider()
dangerous_provider.addAttributes(fields)
dangerous_layer.updateFields()

for i, point in enumerate(dangerous_top4, 1):
    feat = QgsFeature()
    feat.setGeometry(QgsGeometry.fromPointXY(point['point']))
    feat.setAttributes([i, int(point['population']), 'Yüksek'])
    dangerous_provider.addFeature(feat)

dangerous_layer.updateExtents()
QgsProject.instance().addMapLayer(dangerous_layer)

safe_layer = QgsVectorLayer('Point?crs=' + building_layer.crs().authid(),
                            'Guvenli_Noktalar', 'memory')
safe_provider = safe_layer.dataProvider()
safe_provider.addAttributes(fields)
safe_layer.updateFields()

for i, point in enumerate(safe_top4, 1):
    feat = QgsFeature()
    feat.setGeometry(QgsGeometry.fromPointXY(point['point']))
    feat.setAttributes([i, int(point['population']), 'Düşük'])
    safe_provider.addFeature(feat)

safe_layer.updateExtents()
QgsProject.instance().addMapLayer(safe_layer)

# ----------------------------
# Tahliye/Toplanma noktaları
# ----------------------------
gather_fields = QgsFields()
gather_fields.append(QgsField('danger_id', QVariant.Int))
gather_fields.append(QgsField('amenity', QVariant.String))
gather_fields.append(QgsField('dist_m', QVariant.Double))
gather_fields.append(QgsField('note', QVariant.String))

gather_layer = QgsVectorLayer('Point?crs=' + building_layer.crs().authid(),
                              'Tahliye_Noktaları', 'memory')
gather_provider = gather_layer.dataProvider()
gather_provider.addAttributes(gather_fields)
gather_layer.updateFields()

gather_points = []

print("\n=== TAHLİYE / TOPLANMA NOKTALARI (Tehlikeli nokta çevresinde 1000m) ===")
for i, dpt in enumerate(dangerous_top4, 1):
    best = find_gather_point_for_danger(dpt, amenity_layers, crs, GATHER_BUFFER_M)

    if best is None:
        print(f"{i}. Tehlikeli nokta için 1000m içinde park/hastane/itfaiye bulunamadı.")
        continue

    print(f"{i}. Tehlikeli -> {best['layer']} | Mesafe: {best['dist_m']:.1f} m")

    feat = QgsFeature()
    feat.setGeometry(QgsGeometry.fromPointXY(best['point']))
    feat.setAttributes([i, best['layer'], float(best['dist_m']), '1000m buffer içinden en yakın'])
    gather_provider.addFeature(feat)

    gather_points.append({
        'danger_id': i,
        'point': best['point'],
        'amenity': best['layer'],
        'dist_m': best['dist_m']
    })

gather_layer.updateExtents()
QgsProject.instance().addMapLayer(gather_layer)

# ----------------------------
# Opsiyonel rota: Toplanma -> En yakın güvenli
# ----------------------------
if highway_layer is None:
    print("\n[Uyarı] 'highway' katmanı bulunamadı. Rota üretimi atlandı.")
else:
    for gp in gather_points:
        nearest_safe, ds = nearest_safe_point(gp['point'], safe_top4, crs)
        if nearest_safe is None:
            continue

        route = make_route(highway_layer, gp['point'], nearest_safe['point'])
        if route is None:
            print(f"[Uyarı] Rota üretilemedi (danger_id={gp['danger_id']}).")
            continue

        route.setName(f"Rota_Toplanma_to_Guvenli_{gp['danger_id']}")
        QgsProject.instance().addMapLayer(route)

print("\n✓ Bitti.")
print("  - Tehlikeli_Noktalar")
print("  - Guvenli_Noktalar")
print("  - Tahliye_Noktaları")
print("  - (Varsa) Rota_Toplanma_to_Guvenli_*")
