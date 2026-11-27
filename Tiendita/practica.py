import polars as pl
import numpy as np
from datetime import datetime, timedelta
import os
import csv

# 1. Cantidad de ventas simuladas a crear
N = 2_000_000

# 2. Leemos los productos reales que ya tienen en productos.csv
productos = []
costos = {}

if os.path.exists("productos.csv"):
    with open("productos.csv", mode="r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            productos.append(row["nombre"])
            costos[row["nombre"]] = float(row["precio"])

# 3. NumPy fabrica los 2 millones de datos de golpe (sin bucles for)
prod_elegidos = np.random.choice(productos, N)
cantidades = np.random.randint(1, 6, N)
costos_arr = np.array([costos[p] for p in prod_elegidos])

# Generamos fechas aleatorias de los últimos 30 días
fecha_base = datetime(2026, 10, 20, 8, 0)
minutos_aleatorios = np.random.randint(0, 30 * 24 * 60, N)
fechas = [
    (fecha_base + timedelta(minutes=int(m))).strftime("%Y-%m-%d %H:%M")
    for m in minutos_aleatorios
]

# 4. Polars arma la tabla y ordena cronológicamente
df = (
    pl.DataFrame({
        "fecha": fechas,
        "producto": prod_elegidos,
        "precio": costos_arr,
        "cantidad": cantidades,
        "monto_total": costos_arr * cantidades
    })
    .sort("fecha")
    .with_row_index("id_venta", offset=1)
    .with_columns(
        pl.col("id_venta").cast(pl.Int64)
    )
)

# 5. Exportamos a formato columnar comprimido (.parquet)
df.write_parquet("ventas.parquet")

print(f"Se han generado {N} registros en 'ventas.parquet'")