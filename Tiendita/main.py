"""
Title: main.py
Description: API REST para gestionar un inventario de productos electrónicos
con persistencia híbrida CSV/Parquet y análisis automatizado.
Fecha: 15 de octubre de 2026
Actualización: 26 de noviembre de 2026
Autor: Juan Emmanuel Sanchez Castañon
"""

# ==========================================
# IMPORTACIÓN DE LIBRERÍAS
# ==========================================

from fastapi import FastAPI, HTTPException, status, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

import asyncio
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime
import csv
import os

from pydantic import BaseModel, Field
import polars as pl
from apscheduler.schedulers.asyncio import AsyncIOScheduler


# ==========================================
# CONSTANTES GLOBALES
# ==========================================

ARCHIVO_PRODUCTOS = "productos.csv"
ARCHIVO_VENTAS = "ventas.csv"
ARCHIVO_HISTORICO = "ventas.parquet"
ARCHIVO_TEMPORAL = "ventas_temporal.parquet"

ENCABEZADO_VENTAS = [
    "id_venta",
    "fecha",
    "producto",
    "precio",
    "cantidad",
    "monto_total"
]

scheduler = AsyncIOScheduler()
lock = asyncio.Lock()


# ==========================================
# MODELOS PYDANTIC
# ==========================================

class crearProducto(BaseModel):
    nombre: str = Field(
        ...,
        min_length=1,
        description="Nombre del producto"
    )

    precio: float = Field(
        ...,
        gt=0,
        description="Precio del producto"
    )

    cantidad: int = Field(
        ...,
        ge=0,
        description="Cantidad del producto"
    )


class respuestaProducto(BaseModel):
    id: int
    nombre: str
    precio: float
    cantidad: int


class respuestaCompra(BaseModel):
    mensaje: str


# ==========================================
# FUNCIONES AUXILIARES DE PERSISTENCIA
# ==========================================

def obtener_lazy_ventas():
    """
    Une virtualmente el histórico Parquet y las ventas actuales CSV.

    Ambos archivos utilizan el mismo esquema:
    id_venta, fecha, producto, precio, cantidad, monto_total.

    Utiliza LazyFrame para posponer la ejecución de las consultas.
    """

    fuentes = []

    # Histórico Parquet
    if os.path.isfile(ARCHIVO_HISTORICO):

        lf_parquet = pl.scan_parquet(
            ARCHIVO_HISTORICO
        )

        fuentes.append(lf_parquet)

    # Ventas actuales CSV
    if (
        os.path.isfile(ARCHIVO_VENTAS)
        and os.path.getsize(ARCHIVO_VENTAS) > 0
    ):

        with open(
            ARCHIVO_VENTAS,
            "r",
            encoding="utf-8"
        ) as archivo:

            tiene_datos = sum(1 for _ in archivo) > 1

        if tiene_datos:

            lf_csv = pl.scan_csv(
                ARCHIVO_VENTAS
            )

            fuentes.append(lf_csv)

    if not fuentes:
        return None

    return pl.concat(
        fuentes,
        how="vertical_relaxed"
    )


def cargar_inventario_csv():
    """
    Carga los productos registrados en productos.csv.
    """

    productos = []

    if not os.path.exists(ARCHIVO_PRODUCTOS):
        return productos

    with open(
        ARCHIVO_PRODUCTOS,
        mode="r",
        encoding="utf-8"
    ) as archivo:

        reader = csv.DictReader(archivo)

        for row in reader:

            productos.append({
                "id": int(row["id"]),
                "nombre": row["nombre"],
                "precio": float(row["precio"]),
                "cantidad": int(row["cantidad"])
            })

    return productos


def guardar_inventario_csv(productos):
    """
    Guarda el inventario actualizado en productos.csv.
    """

    with open(
        ARCHIVO_PRODUCTOS,
        mode="w",
        newline="",
        encoding="utf-8"
    ) as archivo:

        fieldnames = [
            "id",
            "nombre",
            "precio",
            "cantidad"
        ]

        writer = csv.DictWriter(
            archivo,
            fieldnames=fieldnames
        )

        writer.writeheader()
        writer.writerows(productos)


# ==========================================
# IDENTIFICADORES DE VENTAS
# ==========================================

def obtener_ultimo_id_venta():
    """
    Obtiene el ID máximo considerando el histórico Parquet
    y las ventas pendientes del CSV.
    """

    ultimo_id = 0

    # Consultar histórico Parquet
    if os.path.isfile(ARCHIVO_HISTORICO):

        lf = pl.scan_parquet(
            ARCHIVO_HISTORICO
        )

        columnas = lf.collect_schema().names()

        if "id_venta" not in columnas:

            raise ValueError(
                "El histórico Parquet no utiliza id_venta. "
                "Debes regenerarlo con el esquema nuevo."
            )

        resultado = (
            lf.select(
                pl.col("id_venta").max()
            )
            .collect()
            .item()
        )

        if resultado is not None:

            ultimo_id = max(
                ultimo_id,
                int(resultado)
            )

    # Consultar ventas pendientes CSV
    if (
        os.path.isfile(ARCHIVO_VENTAS)
        and os.path.getsize(ARCHIVO_VENTAS) > 0
    ):

        with open(
            ARCHIVO_VENTAS,
            "r",
            encoding="utf-8"
        ) as archivo:

            reader = csv.DictReader(archivo)

            for fila in reader:

                try:

                    identificador = int(
                        fila["id_venta"]
                    )

                    ultimo_id = max(
                        ultimo_id,
                        identificador
                    )

                except (ValueError, TypeError, KeyError):
                    continue

    return ultimo_id


def registrar_venta_csv(
    producto_nombre: str,
    precio: float,
    cantidad: int = 1
):
    """
    Registra una venta en CSV con un identificador consecutivo.

    Debe ejecutarse dentro del lock de la operación de compra
    para evitar asignaciones simultáneas del mismo identificador.
    """

    # Crear CSV si no existe
    if (
        not os.path.isfile(ARCHIVO_VENTAS)
        or os.path.getsize(ARCHIVO_VENTAS) == 0
    ):

        with open(
            ARCHIVO_VENTAS,
            "w",
            newline="",
            encoding="utf-8"
        ) as archivo:

            writer = csv.writer(archivo)
            writer.writerow(ENCABEZADO_VENTAS)

    nuevo_id = obtener_ultimo_id_venta() + 1

    fecha_actual = datetime.now().strftime(
        "%Y-%m-%d %H:%M:%S"
    )

    monto_total = float(precio) * int(cantidad)

    with open(
        ARCHIVO_VENTAS,
        "a",
        newline="",
        encoding="utf-8"
    ) as archivo:

        writer = csv.writer(archivo)

        writer.writerow([
            nuevo_id,
            fecha_actual,
            producto_nombre,
            float(precio),
            int(cantidad),
            monto_total
        ])

    return nuevo_id


# ==========================================
# CICLO DE VIDA DE LA APLICACIÓN
# ==========================================

@asynccontextmanager
async def lifespan(app: FastAPI):

    # Corte automático cada 2 minutos para pruebas
    if not scheduler.running:

        scheduler.add_job(
            ejecutar_corte_de_caja,
            "interval",
            minutes=2,
            id="corte_de_caja",
            replace_existing=True,
            max_instances=1
        )

        scheduler.start()

    # Configuración alternativa para producción:
    #
    # scheduler.add_job(
    #     ejecutar_corte_de_caja,
    #     "cron",
    #     hour=23,
    #     minute=59
    # )

    yield

    if scheduler.running:
        scheduler.shutdown(wait=False)


# ==========================================
# INICIALIZACIÓN DE FASTAPI
# ==========================================

app = FastAPI(
    lifespan=lifespan
)


# ==========================================
# CONFIGURACIÓN CORS
# ==========================================

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"]
)


# ==========================================
# MIDDLEWARE DE RATE LIMITING
# ==========================================

MAX_REQUESTS = 1000
TIME_WINDOW = 1.0

request_timestamps = deque()


@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):

    loop = asyncio.get_running_loop()
    current_time = loop.time()

    while (
        request_timestamps
        and request_timestamps[0] <= current_time - TIME_WINDOW
    ):

        request_timestamps.popleft()

    if len(request_timestamps) >= MAX_REQUESTS:

        return JSONResponse(
            status_code=429,
            content={
                "error": "Demasiadas peticiones",
                "detail": (
                    "Has excedido el límite de "
                    "1000 peticiones por segundo."
                )
            }
        )

    request_timestamps.append(current_time)

    response = await call_next(request)

    return response


# ==========================================
# ENDPOINTS CRUD
# ==========================================

@app.get("/")
def home():

    return {
        "Message": "Hola bienvenido"
    }


@app.get("/productos")
def getProductos():

    try:

        inventario = cargar_inventario_csv()

        return inventario

    except Exception as error:

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(error)
        )


@app.post(
    "/productos",
    response_model=respuestaProducto,
    status_code=status.HTTP_201_CREATED
)
def addProducto(producto: crearProducto):

    try:

        inventario = cargar_inventario_csv()

        nuevo_id = max(
            [p["id"] for p in inventario],
            default=0
        ) + 1

        nuevo_producto = {
            "id": nuevo_id,
            "nombre": producto.nombre,
            "precio": producto.precio,
            "cantidad": producto.cantidad
        }

        inventario.append(nuevo_producto)

        guardar_inventario_csv(inventario)

        return nuevo_producto

    except Exception as error:

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error al agregar: {str(error)}"
        )


@app.delete("/productos/{producto_id}")
def deleteProducto(producto_id: int):

    try:

        inventario = cargar_inventario_csv()

        for producto in inventario:

            if producto["id"] == producto_id:

                inventario.remove(producto)

                guardar_inventario_csv(inventario)

                return {
                    "Message": "El producto fue eliminado"
                }

        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No fue encontrado el producto"
        )

    except HTTPException:
        raise

    except Exception as error:

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(error)
        )


# ==========================================
# COMPRA DE PRODUCTOS
# ==========================================

@app.post(
    "/productos/{producto_id}",
    response_model=respuestaCompra
)
async def comprarProducto(producto_id: int):

    try:

        async with lock:

            inventario = cargar_inventario_csv()

            objeto_aux = None

            for objeto in inventario:

                if objeto["id"] == producto_id:

                    if objeto["cantidad"] <= 0:

                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail="No hay stock"
                        )

                    objeto_aux = objeto

                    await asyncio.sleep(0.05)

                    objeto["cantidad"] -= 1

                    guardar_inventario_csv(inventario)

                    # Registrar venta
                    registrar_venta_csv(
                        producto_nombre=objeto_aux["nombre"].strip(),
                        precio=objeto_aux["precio"],
                        cantidad=1
                    )

                    break

            if objeto_aux is None:

                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="ID no existe"
                )

        return respuestaCompra(
            mensaje="Producto comprado"
        )

    except HTTPException:
        raise

    except Exception as error:

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error al comprar: {str(error)}"
        )


# ==========================================
# ENDPOINTS ANALÍTICOS CON POLARS
# ==========================================

@app.get("/api/analisis/mas-vendidos")
def obtener_mas_vendidos():
    """
    Obtiene el ranking de productos por ingresos.
    """

    try:

        lf = obtener_lazy_ventas()

        if lf is None:
            return []

        df = (
            lf.group_by("producto")
            .agg(
                pl.col("monto_total")
                .sum()
                .alias("monto_total")
            )
            .sort(
                "monto_total",
                descending=True
            )
            .collect()
        )

        return df.to_dicts()

    except Exception as error:

        raise HTTPException(
            status_code=500,
            detail=f"Error al obtener productos más vendidos: {str(error)}"
        )


@app.get("/api/analisis/ticket-promedio")
def obtener_ticket_promedio():
    """
    Calcula el número de ventas y el ticket promedio.
    """

    try:

        lf = obtener_lazy_ventas()

        if lf is None:

            return {
                "total_ventas": 0,
                "ticket_promedio": 0.0
            }

        stats = (
            lf.select([
                pl.len().alias("total_ventas"),

                pl.col("monto_total")
                .mean()
                .alias("ticket_promedio")
            ])
            .collect()
            .to_dicts()[0]
        )

        return {
            "total_ventas": stats["total_ventas"],
            "ticket_promedio": round(
                stats["ticket_promedio"] or 0.0,
                2
            )
        }

    except Exception as error:

        raise HTTPException(
            status_code=500,
            detail=f"Error al calcular ticket promedio: {str(error)}"
        )


@app.get("/api/analisis/kpis")
def obtener_kpis():
    """
    Retorna los indicadores generales del negocio:
    ingresos totales, producto estrella y ticket promedio.
    """

    try:

        lf = obtener_lazy_ventas()

        if lf is None:

            return {
                "ingresos_totales": 0,
                "producto_estrella": "N/A",
                "ticket_promedio": 0
            }

        # Estadísticas globales
        estadisticas = (
            lf.select([
                pl.col("monto_total")
                .sum()
                .alias("ingresos_totales"),

                pl.col("monto_total")
                .mean()
                .alias("ticket_promedio")
            ])
            .collect()
            .to_dicts()[0]
        )

        # Producto con mayores ingresos
        producto_estrella = (
            lf.group_by("producto")
            .agg(
                pl.col("monto_total")
                .sum()
                .alias("total_ingresos")
            )
            .sort(
                "total_ingresos",
                descending=True
            )
            .limit(1)
            .collect()
        )

        if producto_estrella.is_empty():

            nombre_producto = "N/A"

        else:

            nombre_producto = producto_estrella[
                "producto"
            ][0]

        return {
            "ingresos_totales": round(
                estadisticas["ingresos_totales"] or 0.0,
                2
            ),

            "producto_estrella": nombre_producto,

            "ticket_promedio": round(
                estadisticas["ticket_promedio"] or 0.0,
                2
            )
        }

    except Exception as error:

        raise HTTPException(
            status_code=500,
            detail=f"Error al calcular los KPI: {str(error)}"
        )


# ==========================================
# AUTOMATIZACIÓN: CORTE DE CAJA
# ==========================================

async def ejecutar_corte_de_caja():
    """
    Archiva las ventas pendientes del CSV en Parquet.

    Conserva el histórico existente y agrega únicamente
    las ventas pendientes del CSV.

    Después del corte, el CSV conserva únicamente
    su encabezado.
    """

    async with lock:

        try:

            if not os.path.isfile(ARCHIVO_VENTAS):
                return

            if os.path.getsize(ARCHIVO_VENTAS) == 0:
                return

            # Comprobar que existan ventas además del encabezado
            with open(
                ARCHIVO_VENTAS,
                "r",
                encoding="utf-8"
            ) as archivo:

                tiene_ventas = sum(1 for _ in archivo) > 1

            if not tiene_ventas:
                return

            # Leer ventas pendientes
            df_hoy = (
                pl.scan_csv(ARCHIVO_VENTAS)
                .collect()
            )

            if df_hoy.is_empty():
                return

            # Verificar esquema
            if df_hoy.columns != ENCABEZADO_VENTAS:

                raise ValueError(
                    "El CSV no tiene el esquema esperado. "
                    f"Columnas encontradas: {df_hoy.columns}"
                )

            # Leer histórico existente
            if os.path.isfile(ARCHIVO_HISTORICO):

                df_hist = pl.read_parquet(
                    ARCHIVO_HISTORICO
                )

                if df_hist.columns != ENCABEZADO_VENTAS:

                    raise ValueError(
                        "El Parquet no tiene el esquema esperado. "
                        f"Columnas encontradas: {df_hist.columns}"
                    )

                df_unido = pl.concat(
                    [df_hist, df_hoy],
                    how="vertical"
                )

            else:

                df_unido = df_hoy

            # Guardar histórico temporal
            df_unido.write_parquet(
                ARCHIVO_TEMPORAL
            )

            # Reemplazar histórico anterior
            os.replace(
                ARCHIVO_TEMPORAL,
                ARCHIVO_HISTORICO
            )

            # Vaciar CSV conservando encabezado
            with open(
                ARCHIVO_VENTAS,
                "w",
                newline="",
                encoding="utf-8"
            ) as archivo:

                writer = csv.writer(archivo)

                writer.writerow(
                    ENCABEZADO_VENTAS
                )

            print(
                "Corte de caja completado. "
                f"Registros históricos: {df_unido.height}"
            )

        except Exception as error:

            print(
                f"Error durante el corte de caja: {error}"
            )
