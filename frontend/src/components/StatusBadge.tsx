import React from 'react'

const STATUS_STYLES: Record<string, string> = {
  completed: 'bg-emerald-50 text-emerald-700 ring-emerald-600/20',
  verified: 'bg-emerald-50 text-emerald-700 ring-emerald-600/20',
  passed: 'bg-emerald-50 text-emerald-700 ring-emerald-600/20',
  running: 'bg-blue-50 text-blue-700 ring-blue-600/20',
  pending: 'bg-slate-100 text-slate-700 ring-slate-500/20',
  failed: 'bg-rose-50 text-rose-700 ring-rose-600/20',
  timed_out: 'bg-rose-50 text-rose-700 ring-rose-600/20',
  uncertain: 'bg-amber-50 text-amber-800 ring-amber-600/20',
  interrupted: 'bg-amber-50 text-amber-800 ring-amber-600/20',
  cancelled: 'bg-slate-100 text-slate-600 ring-slate-500/20',
  critical: 'bg-rose-100 text-rose-800 ring-rose-600/30',
  high: 'bg-orange-50 text-orange-700 ring-orange-600/20',
  medium: 'bg-amber-50 text-amber-700 ring-amber-600/20',
  low: 'bg-sky-50 text-sky-700 ring-sky-600/20',
  informational: 'bg-slate-100 text-slate-600 ring-slate-500/20',
  confirmed: 'bg-rose-50 text-rose-700 ring-rose-600/20',
  suspected: 'bg-amber-50 text-amber-700 ring-amber-600/20',
  'needs investigation': 'bg-indigo-50 text-indigo-700 ring-indigo-600/20',
  resolved: 'bg-emerald-50 text-emerald-700 ring-emerald-600/20',
}

export const StatusBadge: React.FC<{ value: string; className?: string }> = ({ value, className = '' }) => {
  const key = (value || 'unknown').toLowerCase()
  const style = STATUS_STYLES[key] || 'bg-slate-100 text-slate-700 ring-slate-500/20'
  return (
    <span
      className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium ring-1 ring-inset ${style} ${className}`}
    >
      {value}
    </span>
  )
}
