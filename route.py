# -*- coding: utf-8 -*-

from qgis.PyQt.QtCore import QObject, QVariant
from qgis.gui import QgsMapToolEmitPoint
from qgis.core import (
    QgsProject, QgsPointXY, QgsGeometry, QgsFeature, QgsVectorLayer, 
    QgsProcessing, QgsField, QgsWkbTypes
)
import processing
import math
import heapq
import traceback
from datetime import datetime

ROADS_LAYER_NAME = "roads"
FLOOD_LAYER_NAME = "flood"

# ===== AKILLI CEZA SİSTEMİ =====
FLOOD_PENALTY_PER_METER = 50.0
FLOOD_BUFFER_M = 5.0
PROXIMITY_PENALTY_ENABLED = True
PROXIMITY_THRESHOLD_M = 15.0
PROXIMITY_PENALTY_FACTOR = 0.3

NODE_SNAP_TOL = 2.0

proj = QgsProject.instance()
project_crs = proj.crs()

def get_layer(name: str):
    lst = proj.mapLayersByName(name)
    if not lst:
        raise RuntimeError(f"'{name}' layer bulunamadı.")
    return lst[0]

def reproject_to(layer, target_crs):
    if layer.crs() == target_crs:
        return layer
    return processing.run("native:reprojectlayer", {
        "INPUT": layer,
        "TARGET_CRS": target_crs,
        "OUTPUT": QgsProcessing.TEMPORARY_OUTPUT
    })["OUTPUT"]

def iter_line_parts(geom: QgsGeometry):
    if geom.isMultipart():
        for pl in geom.asMultiPolyline():
            if len(pl) >= 2:
                yield QgsGeometry.fromPolylineXY(pl)
    else:
        pl = geom.asPolyline()
        if len(pl) >= 2:
            yield geom

def calculate_flood_intersection_length(edge_geom, flood_geom):
    if flood_geom.isEmpty():
        return 0.0
    try:
        intersection = edge_geom.intersection(flood_geom)
        if intersection.isEmpty():
            return 0.0
        return intersection.length()
    except:
        return 0.0

def calculate_proximity_penalty(edge_geom, flood_geom, edge_length):
    if not PROXIMITY_PENALTY_ENABLED or flood_geom.isEmpty():
        return 0.0
    try:
        distance = edge_geom.distance(flood_geom)
        if distance > PROXIMITY_THRESHOLD_M:
            return 0.0
        proximity_ratio = 1.0 - (distance / PROXIMITY_THRESHOLD_M)
        return edge_length * PROXIMITY_PENALTY_FACTOR * proximity_ratio
    except:
        return 0.0

def build_route(start_pt: QgsPointXY, end_pt: QgsPointXY):
    print("\n=== SMART FLOOD-AWARE ROUTING (DIJKSTRA) ===")
    print("Start:", start_pt, "End:", end_pt)
    print("Project CRS:", project_crs.authid())
    print(f"Ayarlar: flood_penalty={FLOOD_PENALTY_PER_METER}/m, buffer={FLOOD_BUFFER_M}m")
    print(f"Yakınlık cezası: {'Aktif' if PROXIMITY_PENALTY_ENABLED else 'Kapalı'}")

    roads_in = get_layer(ROADS_LAYER_NAME)
    flood_in = get_layer(FLOOD_LAYER_NAME)

    roads = reproject_to(roads_in, project_crs)
    flood = reproject_to(flood_in, project_crs)

    print("Roads features:", roads.featureCount(), "CRS:", roads.crs().authid())
    print("Flood features:", flood.featureCount(), "CRS:", flood.crs().authid())

    roads = processing.run("native:fixgeometries", {
        "INPUT": roads,
        "OUTPUT": QgsProcessing.TEMPORARY_OUTPUT
    })["OUTPUT"]

    flood_diss = processing.run("native:dissolve", {
        "INPUT": flood,
        "OUTPUT": QgsProcessing.TEMPORARY_OUTPUT
    })["OUTPUT"]

    if FLOOD_BUFFER_M and FLOOD_BUFFER_M > 0:
        print(f"Flood alanına {FLOOD_BUFFER_M}m buffer uygulanıyor...")
        flood_diss = processing.run("native:buffer", {
            "INPUT": flood_diss,
            "DISTANCE": FLOOD_BUFFER_M,
            "SEGMENTS": 8,
            "DISSOLVE": True,
            "OUTPUT": QgsProcessing.TEMPORARY_OUTPUT
        })["OUTPUT"]

    flood_geom = None
    for f in flood_diss.getFeatures():
        flood_geom = f.geometry()
        break
    if flood_geom is None:
        flood_geom = QgsGeometry()

    # Graph yapısı
    def snap_key(pt: QgsPointXY, tol: float):
        return (round(pt.x()/tol), round(pt.y()/tol))

    node_id = {}
    nodes = []
    adj = {}

    def get_node(pt: QgsPointXY):
        k = snap_key(pt, NODE_SNAP_TOL)
        if k in node_id:
            return node_id[k]
        nid = len(nodes)
        node_id[k] = nid
        nodes.append(pt)
        adj[nid] = []
        return nid

    edge_count = 0
    flooded_edges = 0
    total_flood_length = 0.0
    
    for feat in roads.getFeatures():
        g0 = feat.geometry()
        if g0 is None or g0.isEmpty():
            continue
        for g in iter_line_parts(g0):
            pl = g.asPolyline()
            a = QgsPointXY(pl[0])
            b = QgsPointXY(pl[-1])
            u = get_node(a)
            v = get_node(b)

            length = g.length()
            if length <= 0:
                continue

            flood_length = calculate_flood_intersection_length(g, flood_geom)
            
            if flood_length > 0:
                flood_cost = flood_length * FLOOD_PENALTY_PER_METER
                safe_length = length - flood_length
                safe_cost = safe_length * 1.0
                w = safe_cost + flood_cost
                flooded_edges += 1
                total_flood_length += flood_length
            else:
                proximity_cost = calculate_proximity_penalty(g, flood_geom, length)
                w = length * 1.0 + proximity_cost

            adj[u].append((v, w, g))
            adj[v].append((u, w, g))
            edge_count += 1

    print(f"Graph: nodes={len(nodes)}, edges={edge_count}")
    print(f"Flood kesişimi: {flooded_edges} edge, toplam {total_flood_length:.1f}m")
    
    if edge_count == 0:
        raise RuntimeError("Graph boş: roads layer'dan edge üretilmedi.")

    def nearest_node(p: QgsPointXY):
        best_i = None
        best_d2 = float("inf")
        for i, pt in enumerate(nodes):
            d2 = (pt.x()-p.x())**2 + (pt.y()-p.y())**2
            if d2 < best_d2:
                best_d2 = d2
                best_i = i
        return best_i, math.sqrt(best_d2)

    s_node, sd = nearest_node(start_pt)
    t_node, td = nearest_node(end_pt)
    print(f"Nearest: start_dist={sd:.2f}m, end_dist={td:.2f}m")

    # Dijkstra algoritması
    def dijkstra(src, dst):
        pq = [(0.0, src)]
        dist = {src: 0.0}
        prev = {src: None}
        visited_nodes = 0
        
        while pq:
            d, u = heapq.heappop(pq)
            visited_nodes += 1
            
            if u == dst:
                return prev, d, visited_nodes
            if d != dist.get(u, None):
                continue
            for v, w, g in adj.get(u, []):
                nd = d + w
                if nd < dist.get(v, float("inf")):
                    dist[v] = nd
                    prev[v] = (u, g)
                    heapq.heappush(pq, (nd, v))
        return None, None, visited_nodes

    prev, total_cost, visited_nodes = dijkstra(s_node, t_node)
    if prev is None:
        raise RuntimeError("No route: ağda bağlantı yok (veya çok kopuk).")

    # Rotayı yeniden oluştur
    edge_geoms = []
    cur = t_node
    route_flood_length = 0.0
    route_total_length = 0.0
    num_segments = 0
    flooded_segments = 0
    
    while cur != s_node:
        step = prev.get(cur, None)
        if step is None:
            raise RuntimeError("Path reconstruction failed.")
        cur, g = step[0], step[1]
        edge_geoms.append(g)
        
        edge_len = g.length()
        route_total_length += edge_len
        flood_len = calculate_flood_intersection_length(g, flood_geom)
        route_flood_length += flood_len
        num_segments += 1
        
        if flood_len > 0:
            flooded_segments += 1
        
    edge_geoms.reverse()

    # Başlangıç ve bitiş için kuş uçuşu bağlantılar
    start_connection = QgsGeometry.fromPolylineXY([start_pt, nodes[s_node]])
    end_connection = QgsGeometry.fromPolylineXY([nodes[t_node], end_pt])
    
    start_connection_len = start_connection.length()
    end_connection_len = end_connection.length()

    # Statistical values (kuş uçuşu bağlantıları dahil)
    total_route_length = route_total_length + start_connection_len + end_connection_len
    safe_length = route_total_length - route_flood_length
    flood_percentage = (route_flood_length / route_total_length * 100) if route_total_length > 0 else 0
    efficiency_ratio = route_total_length / total_cost if total_cost > 0 else 0
    
    # Euclidean distance (en kısa mesafe)
    euclidean_dist = math.sqrt((end_pt.x()-start_pt.x())**2 + (end_pt.y()-start_pt.y())**2)
    detour_ratio = (total_route_length / euclidean_dist) if euclidean_dist > 0 else 0

    print(f"\n📊 ROTA İSTATİSTİKLERİ:")
    print(f"   Algoritma: Dijkstra")
    print(f"   Ziyaret edilen node: {visited_nodes}/{len(nodes)}")
    print(f"   Toplam segment: {num_segments}")
    print(f"   Başlangıç bağlantısı: {start_connection_len:.1f}m (kuş uçuşu)")
    print(f"   Yol ağı uzunluğu: {route_total_length:.1f}m")
    print(f"   Bitiş bağlantısı: {end_connection_len:.1f}m (kuş uçuşu)")
    print(f"   TOPLAM ROTA: {total_route_length:.1f}m")
    print(f"   Flood geçişi: {route_flood_length:.1f}m ({flood_percentage:.1f}%)")
    print(f"   Güvenli kısım: {safe_length:.1f}m")
    print(f"   Toplam maliyet: {total_cost:.1f}")
    print(f"   Euclidean mesafe: {euclidean_dist:.1f}m")
    print(f"   Detour oranı: {detour_ratio:.2f}")

    # Start and end point edges
    start_connection = QgsGeometry.fromPolylineXY([start_pt, nodes[s_node]])
    end_connection = QgsGeometry.fromPolylineXY([nodes[t_node], end_pt])
    
    start_connection_len = start_connection.length()
    end_connection_len = end_connection.length()
    
    # Total route (kuş uçuşu + yol + kuş uçuşu)
    route_geom = start_connection
    for g in edge_geoms:
        route_geom = route_geom.combine(g)
    route_geom = route_geom.combine(end_connection)

    if route_geom is None or route_geom.isEmpty():
        raise RuntimeError("Üretilen route geometry boş.")

    try:
        merged = processing.run("native:linemerge", {
            "INPUT": route_geom,
            "OUTPUT": QgsProcessing.TEMPORARY_OUTPUT
        })["OUTPUT"]
        mg = None
        for f in merged.getFeatures():
            mg = f.geometry()
            break
        if mg and not mg.isEmpty():
            route_geom = mg
    except Exception:
        pass

    # ===== AKADEMİK ATTRIBUTE TABLE =====
    route_layer = QgsVectorLayer(
        f"LineString?crs={project_crs.authid()}", 
        "DijkstraRoute_Academic", 
        "memory"
    )
    prov = route_layer.dataProvider()

    # Field'ları ekle
    fields = [
        # 1. Algoritma Bilgileri
        QgsField("algorithm", QVariant.String),
        QgsField("timestamp", QVariant.String),
        
        # 2. Temel Metrikler
        QgsField("total_len_m", QVariant.Double),
        QgsField("road_net_m", QVariant.Double),
        QgsField("start_conn_m", QVariant.Double),
        QgsField("end_conn_m", QVariant.Double),
        QgsField("euclidean_m", QVariant.Double),
        QgsField("detour_ratio", QVariant.Double),
        
        # 3. Flood Metrikleri
        QgsField("flood_len_m", QVariant.Double),
        QgsField("safe_len_m", QVariant.Double),
        QgsField("flood_pct", QVariant.Double),
        QgsField("flood_segs", QVariant.Int),
        
        # 4. Maliyet Analizi
        QgsField("total_cost", QVariant.Double),
        QgsField("efficiency", QVariant.Double),
        QgsField("penalty_pm", QVariant.Double),
        
        # 5. Graf Metrikleri
        QgsField("num_segments", QVariant.Int),
        QgsField("visited_nodes", QVariant.Int),
        QgsField("total_nodes", QVariant.Int),
        QgsField("total_edges", QVariant.Int),
        
        # 6. Parametreler
        QgsField("buffer_m", QVariant.Double),
        QgsField("prox_penalty", QVariant.Bool),
        QgsField("prox_thresh_m", QVariant.Double),
        
        # 7. Konum Bilgileri
        QgsField("start_x", QVariant.Double),
        QgsField("start_y", QVariant.Double),
        QgsField("end_x", QVariant.Double),
        QgsField("end_y", QVariant.Double),
    ]
    
    prov.addAttributes(fields)
    route_layer.updateFields()

    # Feature oluştur ve değerleri ata
    feat = QgsFeature(route_layer.fields())
    feat.setGeometry(route_geom)
    
    feat.setAttribute("algorithm", "Dijkstra")
    feat.setAttribute("timestamp", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    
    feat.setAttribute("total_len_m", round(total_route_length, 2))
    feat.setAttribute("road_net_m", round(route_total_length, 2))
    feat.setAttribute("start_conn_m", round(start_connection_len, 2))
    feat.setAttribute("end_conn_m", round(end_connection_len, 2))
    feat.setAttribute("euclidean_m", round(euclidean_dist, 2))
    feat.setAttribute("detour_ratio", round(detour_ratio, 3))
    
    feat.setAttribute("flood_len_m", round(route_flood_length, 2))
    feat.setAttribute("safe_len_m", round(safe_length, 2))
    feat.setAttribute("flood_pct", round(flood_percentage, 2))
    feat.setAttribute("flood_segs", flooded_segments)
    
    feat.setAttribute("total_cost", round(total_cost, 2))
    feat.setAttribute("efficiency", round(efficiency_ratio, 3))
    feat.setAttribute("penalty_pm", FLOOD_PENALTY_PER_METER)
    
    feat.setAttribute("num_segments", num_segments)
    feat.setAttribute("visited_nodes", visited_nodes)
    feat.setAttribute("total_nodes", len(nodes))
    feat.setAttribute("total_edges", edge_count)
    
    feat.setAttribute("buffer_m", FLOOD_BUFFER_M)
    feat.setAttribute("prox_penalty", PROXIMITY_PENALTY_ENABLED)
    feat.setAttribute("prox_thresh_m", PROXIMITY_THRESHOLD_M)
    
    feat.setAttribute("start_x", round(start_pt.x(), 2))
    feat.setAttribute("start_y", round(start_pt.y(), 2))
    feat.setAttribute("end_x", round(end_pt.x(), 2))
    feat.setAttribute("end_y", round(end_pt.y(), 2))

    prov.addFeatures([feat])
    route_layer.updateExtents()

    QgsProject.instance().addMapLayer(route_layer)
    print("✅ DijkstraRoute_Academic eklendi (Attribute Table dolu)")
    print("=== ROUTING TAMAMLANDI ===\n")


class ClickTwoPoints(QObject):
    def __init__(self):
        super().__init__()
        self.canvas = iface.mapCanvas()
        self.tool = QgsMapToolEmitPoint(self.canvas)
        self.tool.canvasClicked.connect(self._clicked)
        self.points = []
        self.prev_tool = self.canvas.mapTool()

    def start(self):
        self.points = []
        self.prev_tool = self.canvas.mapTool()
        self.canvas.setMapTool(self.tool)
        print("🟢 Haritaya tıkla: START point")

    def _clicked(self, point, button):
        p = QgsPointXY(point.x(), point.y())
        self.points.append(p)

        if len(self.points) == 1:
            print(f"✅ START seçildi: {p}")
            print("🔴 Haritaya tıkla: END point")
            return

        if len(self.points) == 2:
            print(f"✅ END seçildi: {p}")
            self.canvas.setMapTool(self.prev_tool)

            try:
                build_route(self.points[0], self.points[1])
            except Exception as e:
                print("❌ HATA:", str(e))
                traceback.print_exc()
            finally:
                print("Tekrar denemek için: clicker.start()")

clicker = ClickTwoPoints()
clicker.start()