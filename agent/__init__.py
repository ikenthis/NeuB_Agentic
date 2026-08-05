"""Agente de exportacion remota de planos de Revit.

Vigila una carpeta sincronizada (OneDrive / SharePoint), recoge ordenes de
trabajo dejadas ahi desde el movil, lanza Revit para exportar las laminas a
PDF y devuelve el resultado a la misma carpeta.
"""

__version__ = "1.0.0"
