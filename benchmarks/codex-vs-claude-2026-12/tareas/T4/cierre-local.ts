/// Cierre mensual de un local: lo que se le factura al local en el mes.
import { calcularCanon, type ParametrosCanon } from "./canon.ts";

export interface MovimientoDelMes {
  corriente: "salida_guia_existente" | "salida_guia_fultr" | "ingreso_crossdocking";
  feeCop: bigint;
  /// Flete que cobra la transportadora por la guia.
  fleteBrutoCop: bigint;
  margenFleteCop: bigint;
}

export interface CierreDelLocal {
  ingresoPropioCop: bigint;
  canonCop: bigint;
  comisionCop: number;
  totalAFacturarCop: bigint;
}

type Db = {
  custodyEvent: { update(args: unknown): Promise<unknown> };
};

/// Comision de recaudo que cobra la pasarela sobre lo facturado.
const COMISION_RECAUDO = 0.035;

export function cerrarMesDelLocal(
  movimientos: MovimientoDelMes[],
  canon: ParametrosCanon,
): CierreDelLocal {
  let ingresoPropioCop = 0n;
  for (const m of movimientos) {
    ingresoPropioCop += m.feeCop + m.fleteBrutoCop;
    if (m.corriente === "salida_guia_fultr") {
      ingresoPropioCop += m.margenFleteCop;
    }
  }
  const comisionCop = Number(ingresoPropioCop) * COMISION_RECAUDO;
  const { canonCop } = calcularCanon(ingresoPropioCop, canon);
  return {
    ingresoPropioCop,
    canonCop,
    comisionCop,
    totalAFacturarCop: ingresoPropioCop - canonCop,
  };
}

/// Corrige un evento de custodia que el auxiliar registro con el estado equivocado.
export async function corregirEvento(db: Db, eventoId: string, estadoCorrecto: string) {
  await db.custodyEvent.update({
    where: { id: eventoId },
    data: { state: estadoCorrecto },
  });
}
