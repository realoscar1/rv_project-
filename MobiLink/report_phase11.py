"""Generate a short LaTeX subsection for the MobiLink Prism report from evaluation_summary.json."""
from __future__ import annotations
import json
from pathlib import Path
ROOT=Path(__file__).resolve().parent

def main(results_dir: Path | None = None):
    results_dir = results_dir or ROOT/'results'
    s=json.loads((results_dir/'evaluation_summary.json').read_text(encoding='utf-8'))
    b,m=s['baseline'],s['mobilink']
    tex=r'''% Insert into the MobiLink Prism report where experimental results are discussed.
% This section presents SIMULATED results, not field measurements.
% Requires \usepackage{graphicx} in the report preamble.
\section{Experimental Evaluation}
\subsection{Simulation Setup}
MobiLink was evaluated using \textbf{__N__ synthetic paired scenarios} (random seed __SEED__).
The scenarios vary train delays, estimated and actual train arrival times, walking time,
transfer demand, bus occupancy, downstream delay assumptions, and operator responses.
Both baselines use identical external conditions. The simulation reuses the implemented
\texttt{assess\_connection} decision engine, but is not an end-to-end radio experiment.
The Oeiras-to-IST Taguspark journey is represented by an illustrative or historical planning snapshot,
not verified live schedules. Reference: __SCENARIO_LABEL__. Status: __STATUS__.

\subsection{Results}
\begin{table}[htbp]
\centering
\caption{Synthetic fixed-schedule and MobiLink comparison (n=__N__).}
\begin{tabular}{lrr}
\hline
Metric & Fixed schedule & MobiLink \\
\hline
First-bus connection (\%) & __B_FIRST__ & __M_FIRST__ \\
Any known bus connection (\%) & __B_ANY__ & __M_ANY__ \\
Arrival at campus by 09:30 (\%) & __B_TIME__ & __M_TIME__ \\
Mean stop waiting time (min) & __B_WAIT__ & __M_WAIT__ \\
\hline
\end{tabular}
\end{table}
A total of __REQ__ holds were requested, of which __APP__ were applied following
simulated operator approval. This introduced __EXTRA__ minutes of cumulative bus delay
across all simulated trials. These are simulated outcomes for the selected scenario, not a measured improvement
in railway or bus operations. Any unknown onward connection is left censored.

\begin{figure}[htbp]
    \centering
    \includegraphics[width=0.95\linewidth]{results/comparison_rates.png}
    \caption{Simulated connection and arrival rates with and without MobiLink.}
    \label{fig:phase11_comparison}
\end{figure}

\begin{figure}[htbp]
    \centering
    \includegraphics[width=0.9\linewidth]{results/delay_sensitivity.png}
    \caption{Sensitivity of the first-bus connection rate to train delays in the synthetic scenarios.}
    \label{fig:phase11_delay}
\end{figure}

\subsection{Limitations}
These results describe a controlled scenario study, not measured transport performance.
Passenger demand, downstream impacts, travel-time variation, and operator responses are
synthetic assumptions. No later service after the two modeled buses is assumed, so
__MISSING__ scenarios lack a known onward arrival and their waiting times are excluded
from the waiting-time mean. The evaluation does not estimate citywide effects,
real-world driver compliance, ITS-G5 latency or rail operator integration. Field data
and hardware experiments are required before claiming operational effectiveness.
'''
    vals={'SCENARIO_LABEL':str(s.get('scenario_label','simulation')).replace('_','-'),
       'STATUS':str(s.get('source_status','SYNTHETIC')).replace('_','-'),
       'N':str(s['scenarios']),'SEED':str(s['seed']),
       'B_FIRST':str(b['first_bus_connection_rate_pct']),'M_FIRST':str(m['first_bus_connection_rate_pct']),
       'B_ANY':str(b['connection_success_rate_pct']),'M_ANY':str(m['connection_success_rate_pct']),
       'B_TIME':str(b['on_time_for_0930_pct']),'M_TIME':str(m['on_time_for_0930_pct']),
       'B_WAIT':str(b['mean_wait_minutes']),'M_WAIT':str(m['mean_wait_minutes']),
       'REQ':str(s['hold_requests']),'APP':str(s['approved_holds']),
       'EXTRA':str(s['additional_bus_delay_total_minutes']),
       'MISSING':str(s['unpaired_missing_arrival_scenarios'])}
    for k,v in vals.items():tex=tex.replace('__'+k+'__',v)
    relative=('results/oeiras_pilot/' if results_dir.name=='oeiras_pilot' else 'results/')
    tex=tex.replace('{results/', '{'+relative)
    path=results_dir/'PRISM_Phase11_Results.tex'
    path.write_text(tex,encoding='utf-8')
    print(path)
if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--results',type=Path,default=ROOT/'results')
    main(parser.parse_args().results)
