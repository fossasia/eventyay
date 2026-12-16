const escapeHtml = (value) =>
    String(value).replace(/[&<>"']/g, (char) => ({
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        '"': '&quot;',
        "'": '&#39;',
    }[char]))

/** Draws the donut chart of responses on a custom field's page. */
const renderChart = () => {
    const serverData = document.getElementById("question-data")
    const canvas = document.getElementById("question-answers")
    // Fields without answers, file fields and fields with 50+ different answers have no chart.
    if (!serverData || !canvas) return
    const data = JSON.parse(serverData.dataset.states)
    const url = serverData.dataset.url
    const options = {
      series: data.map(e => e.count),
      labels: data.map(e => e.answer || e.options__answer),
      chart: {
        width: 420,
        type: 'donut',
        events: {
          dataPointSelection: (event, chartContext, config) => {
            const clickedData = data[config.dataPointIndex]
            // Match the table: reviewers and custom responses have no matching list filter.
            if (!url || !clickedData || clickedData.other_answer) return
            if (clickedData.answer) {
              window.location.href = url + "answer=" + encodeURIComponent(clickedData.answer)
            } else {
              window.location.href = url + "answer__options=" + encodeURIComponent(clickedData.options)
            }
          },
          dataPointMouseEnter: (event, chartContext, config) => {
            const hoveredData = data[config.dataPointIndex]
            if (url && hoveredData && !hoveredData.other_answer) canvas.style.cursor = "pointer"
          },
          dataPointMouseLeave: () => {
            canvas.style.cursor = "inherit"
          },
        },
      },
      dataLabels: {
        enabled: false
      },
      legend: {
        formatter: function(val, opts) {
          if (val.length > 15) val = val.slice(0, 15) + "…"
          return escapeHtml(val) + " - " + opts.w.globals.series[opts.seriesIndex]
        },
        position: "bottom",
      },
      responsive: [{
        breakpoint: 480,
        options: {
          chart: {
            width: 200
          },
          legend: {
            position: 'bottom'
          }
        }
      }],
      plotOptions: {
        pie: {
          donut: {
            labels: {
              show: true,
              name: {
                formatter: (val) => {
                  if (val.length < 15) return val
                  return val.slice(0, 15) + "…"
                }
              }
            }
          }
        }
      },
      tooltip: {
        enabled: false
      }
    };

    let chart = new ApexCharts(document.querySelector("#question-answers"), options);
    chart.render();
}

onReady(() => renderChart())
