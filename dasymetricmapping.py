from qgis.core import QgsProject, QgsField, edit
from PyQt5.QtCore import QVariant

# ========== 
total_population = "number"
layer_name = 'building layer name'

# Akademik parametreler
min_household_size = 3  # Minimum hane halkı büyüklüğü (Türkiye ortalaması ~3.5)
avg_floor_count = 3     # Ortalama kat sayısı (eğer veri yoksa)
min_area_per_person = 15  # Kişi başına minimum m² (yasal minimum ~10-15 m²)

# Eğer katmanınızda 'kat_sayisi' veya 'floors' gibi alan varsa:
floor_field_name = None  # Örnek: 'kat_sayisi' veya None
# =========================================================

# Mevcut katmanları listele
print("Mevcut katmanlar:")
for layer in QgsProject.instance().mapLayers().values():
    print(f"  - {layer.name()}")

# Binalar katmanını al
layers = QgsProject.instance().mapLayersByName(layer_name)
if not layers:
    print(f"\nHATA: '{layer_name}' katmanı bulunamadı!")
    raise Exception(f"Katman bulunamadı: {layer_name}")

buildings = layers[0]
print(f"\nSeçilen katman: {layer_name}")
print(f"Toplam bina sayısı: {buildings.featureCount()}")

# Alan kontrolü
fields = buildings.fields()
field_names = [field.name() for field in fields]
has_floor_data = floor_field_name and floor_field_name in field_names

if has_floor_data:
    print(f"Kat bilgisi kullanılacak: {floor_field_name}")
else:
    print(f"Kat bilgisi yok, ortalama {avg_floor_count} kat varsayılacak")

# 1. ADIM: Ağırlıklı alan hesapla (kat sayısı × taban alanı)
total_weighted_area = 0
building_data = []

for feature in buildings.getFeatures():
    geom = feature.geometry()
    base_area = geom.area()

    # Kat sayısını al veya varsayılanı kullan
    if has_floor_data:
        floors = feature[floor_field_name] or avg_floor_count
    else:
        floors = avg_floor_count
    
    weighted_area = base_area * floors
    total_weighted_area += weighted_area
    
    building_data.append({
        'id': feature.id(),
        'base_area': base_area,
        'floors': floors,
        'weighted_area': weighted_area
    })

print(f"\nToplam ağırlıklı alan: {total_weighted_area:.2f} m²")
print(f"Kişi başına ortalama alan: {total_weighted_area/total_population:.2f} m²")

# 2. ADIM: İlk nüfus dağılımı (alan oranına göre)
for bdata in building_data:
    raw_population = (bdata['weighted_area'] / total_weighted_area) * total_population
    bdata['raw_pop'] = raw_population

# 3. ADIM: Her binaya minimum hane büyüklüğü ata, kalanı dağıt
total_buildings = len(building_data)
base_population = total_buildings * min_household_size

if base_population > total_population:
    print(f"\nUYARI: Toplam nüfus ({total_population}) tüm binalara minimum hane ({min_household_size}) atamak için yetersiz!")
    print(f"Gerekli minimum: {base_population}")
    print("Minimum hane büyüklüğü otomatik olarak düşürülüyor...")
    min_household_size = int(total_population / total_buildings)
    base_population = total_buildings * min_household_size
    print(f"Yeni minimum hane büyüklüğü: {min_household_size}")

remaining_population = total_population - base_population
print(f"\nTemel dağıtım: {total_buildings} bina × {min_household_size} kişi = {base_population}")
print(f"Dağıtılacak ek nüfus: {remaining_population}")

# Her binaya önce minimum hane büyüklüğünü ver
for bdata in building_data:
    bdata['final_pop'] = min_household_size

# Kalan nüfusu ağırlıklı alana göre dağıt
if remaining_population > 0:
    for bdata in building_data:
        additional_pop = (bdata['weighted_area'] / total_weighted_area) * remaining_population
        bdata['raw_additional'] = additional_pop
        bdata['final_pop'] += additional_pop

# 4. ADIM: Integer'a yuvarlama ve dengeleme
# Önce tam sayıya yuvarla
for bdata in building_data:
    bdata['final_pop'] = int(round(bdata['final_pop']))
    # Her bina en az minimum hane büyüklüğüne sahip olmalı
    if bdata['final_pop'] < min_household_size:
        bdata['final_pop'] = min_household_size

assigned_total = sum([b['final_pop'] for b in building_data])
difference = total_population - assigned_total

print(f"\nYuvarlama öncesi toplam: {assigned_total}")
print(f"Fark: {difference}")

# Farkı en büyük binalara dağıt (artık 0 nüfuslu bina yok)
if difference != 0:
    sorted_buildings = sorted(building_data, 
                            key=lambda x: x['weighted_area'], reverse=True)
    
    step = 1 if difference > 0 else -1
    for i in range(abs(difference)):
        if i < len(sorted_buildings):
            sorted_buildings[i]['final_pop'] += step

# 5. ADIM: QGIS'e yaz
if 'nufus' not in field_names:
    buildings.dataProvider().addAttributes([QgsField('nufus', QVariant.Int)])
    buildings.updateFields()

with edit(buildings):
    for bdata in building_data:
        feature = buildings.getFeature(bdata['id'])
        feature['nufus'] = bdata['final_pop']
        buildings.updateFeature(feature)

# 6. ADIM: Sonuçları raporla
final_total = sum([b['final_pop'] for b in building_data])

print("\n" + "="*50)
print("SONUÇLAR:")
print("="*50)
print(f"Hedef nüfus: {total_population}")
print(f"Dağıtılan nüfus: {final_total}")
print(f"Fark: {abs(total_population - final_total)}")
print(f"Toplam bina sayısı: {len(building_data)}")
print(f"Minimum hane büyüklüğü: {min_household_size} (her binada)")

# İstatistikler
populations = [b['final_pop'] for b in building_data]
print(f"\nNüfus istatistikleri:")
print(f"  Min: {min(populations)}")
print(f"  Max: {max(populations)}")
print(f"  Ortalama: {sum(populations)/len(populations):.1f}")

buildings.triggerRepaint()
print("\n✓ Nüfus dağılımı tamamlandı!")