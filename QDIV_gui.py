# -*- coding: utf-8 -*-
"""
QDIV-gui : Python Graphical User Interface for Position-Sensitive Neutron Detectors read-out by the resistive-charge-division method implemented in the QDIV firmware initially developped at the ILL and running in CAEN digitizers

Created on Sat Jul 11 07:41:13 2026

@author: marchalj
"""
version="23.07.2026"

import plotly.express as px
import asyncio
import importlib
import re
from nicegui import app,run,ui,html
import numpy as np
import time
from datetime import date
#import pandas as pd
from plotly.subplots import make_subplots
import csv
import math
import os
import random
import threading

######################################################################
# GUI iniitialisation
######################################################################
# QDIV-gui modules
import detectors
import config
import caen
import virtual_digitizer

# Global variables
UI_TIMER_REFRESH_PERIOD=0.1
SCOPE_NOTIFICATION=None
RMS_TABLE=[]
OFFSET_TABLE=[]
TRACES_COUNTER=0
TRACES_TO_SAVE_COUNTER=0
global IM,PHS,COUNTS,LIST_DATA
IM=np.zeros([config.det.nb_of_tubes,config.nb_of_pixels_per_tube]) # Position histogram (2D image)
PHS=np.zeros([config.det.nb_of_tubes,config.nb_of_bins_in_spectrum]) # A+B sum histogram (Pulse Height Spectra)
PH_VS_POSITION=np.zeros([config.det.nb_of_tubes,config.nb_of_pixels_per_tube]) # Pulse Height vs position 
PHS_A=PHS
PHS_B=PHS
COUNTS=0
LIST_DATA=[]
ELAPSED_TIME=1
# Data read-out thread : the digitizer buffers are emptied in a dedicated thread so that the
# plot refresh (which runs in the GUI thread) never interrupts the read-out and the count rate
# is preserved
DATA_LOCK=threading.Lock() # protects the histograms shared by the read-out thread and the plots
DATA_READER_THREAD=None
DATA_READER_STOP_EVENT=None
DATA_READER_ERROR=None
LAST_BUFFER_READ_TIME=0
LIST_SAVING_ENABLED=False # snapshot of list_saving_checkbox (the thread must not touch the GUI)

ANALOG_MAX_LIST=[]
ANALOG_MIN_LIST=[]
NOISE_SPECTRUM_FREQUENCIES=np.array([])
NOISE_SPECTRUM_INPUT=np.empty((2, 0))
NOISE_SPECTRUM_OUTPUT=np.empty((2, 0))
SCOPE_INPUT_VARIANCE_STATS=(0.0, 0.0, 0.0)
SCOPE_OUTPUT_VARIANCE_STATS=(0.0, 0.0, 0.0)
SINGLE_TUBE_GAUSSIAN_ROI=None
DIGITIZER_NOTIFICATION=None
DIGITIZER_CONNECTION_CHECK_PERIOD=5
DIGITIZER_RECONNECT_IN_PROGRESS=False
    
# Digitizer object creation
DIGITIZER_CONNECTION_ERROR = None
if config.debug_mode:
    digitizer=virtual_digitizer.debug_mode_digitizer()
else:
    digitizer=caen.digitizer()
    DIGITIZER_CONNECTION_ERROR = digitizer.connection_error


def persist_hardware_selection(model):
    if model not in ("R5560", "DT1260"):
        raise ValueError(f"Unsupported digitizer model: {model}")

    config_path = config.__file__
    with open(config_path, 'r', encoding='utf-8', newline='') as config_file:
        source = config_file.read()

    pattern = re.compile(
        r'(?m)^([ \t]*hardware[ \t]*=[ \t]*)(["\'])(?:R5560|DT1260)\2'
    )
    matches = list(pattern.finditer(source))
    if len(matches) != 1:
        raise RuntimeError("Expected exactly one active hardware setting in config.py")

    match = matches[0]
    updated_source = (
        source[:match.start()]
        + match.group(1)
        + repr(model)
        + source[match.end():]
    )
    with open(config_path, 'w', encoding='utf-8', newline='') as config_file:
        config_file.write(updated_source)


def persist_register_filename(filename):
    if config.hardware not in ("R5560", "DT1260"):
        raise ValueError(f"Unsupported digitizer model: {config.hardware}")

    config_path = config.__file__
    with open(config_path, 'r', encoding='utf-8', newline='') as config_file:
        source = config_file.read()

    model_pattern = re.compile(
        rf'(?ms)^[ \t]*case ["\']{re.escape(config.hardware)}["\']:[\s\S]*?'
        rf'(?=^[ \t]*case ["\'](?:R5560|DT1260)["\']|\Z)'
    )
    model_matches = list(model_pattern.finditer(source))
    if len(model_matches) != 1:
        raise RuntimeError(
            f"Expected exactly one {config.hardware} configuration block in config.py"
        )

    model_match = model_matches[0]
    assignment_pattern = re.compile(
        r'(?m)^([ \t]*register_filename[ \t]*=[ \t]*).*$'
    )
    assignments = list(assignment_pattern.finditer(model_match.group()))
    if len(assignments) != 1:
        raise RuntimeError(
            f"Expected exactly one register_filename assignment for {config.hardware}"
        )

    assignment = assignments[0]
    stored_filename = filename.replace('\\', '/')
    updated_model = (
        model_match.group()[:assignment.start()]
        + assignment.group(1)
        + repr(stored_filename)
        + model_match.group()[assignment.end():]
    )
    updated_source = (
        source[:model_match.start()]
        + updated_model
        + source[model_match.end():]
    )
    with open(config_path, 'w', encoding='utf-8', newline='') as config_file:
        config_file.write(updated_source)
    config.register_filename = stored_filename
    
# Data saving folder creation 
def check_data_folder(path):
        if os.path.exists(path) == 0:
            os.makedirs(path)
            print('Directory ' + path + ' created')

######################################################################
# Data acquisition
######################################################################

def reset_acquisition_variables():
    global IM,PHS,PHS_A,PHS_B,COUNTS,LIST_DATA,PH_VS_POSITION
    with DATA_LOCK:
        IM=np.zeros([config.det.nb_of_tubes,config.nb_of_pixels_per_tube])
        PHS=np.zeros([config.det.nb_of_tubes,config.nb_of_bins_in_spectrum])
        PHS_A=PHS
        PHS_B=PHS
        COUNTS=0
        LIST_DATA=[]
        PH_VS_POSITION=np.zeros([config.det.nb_of_tubes,config.nb_of_pixels_per_tube])

def read_data():
    global IM,PHS,PHS_A,PHS_B,COUNTS,LIST_DATA,PH_VS_POSITION
    [timestamp_list,channel_list,energy_A_list,energy_B_list,buffer_read_time]=digitizer.read_data()

    timestamp_array = np.array(timestamp_list, dtype=np.float64)
    channel_array = np.array(channel_list, dtype=np.int32)
    energy_A_array = np.array(energy_A_list, dtype=np.float64)
    energy_B_array = np.array(energy_B_list, dtype=np.float64)

    total_energy_array = energy_A_array + energy_B_array

    valid_array = (
        (channel_array >= 0)
        & (channel_array < config.det.nb_of_tubes)
        & (total_energy_array > 0)
    )

    timestamp_array = timestamp_array[valid_array]
    channel_array = channel_array[valid_array]
    energy_A_array = energy_A_array[valid_array]
    energy_B_array = energy_B_array[valid_array]
    total_energy_array = total_energy_array[valid_array]

    # Charge division : position is in [0,nb_of_pixels_per_tube-1] (B=0 would give an extra bin)
    position_array=np.minimum(np.int32(config.nb_of_pixels_per_tube*energy_A_array/total_energy_array),config.nb_of_pixels_per_tube-1)
    yrange=(np.arange(0,2*2**16+1,int(2*2**16/config.nb_of_bins_in_spectrum)))-0.5
    xrange=np.arange(config.det.nb_of_tubes+1)-0.5
    HISTO_ENERGY=np.histogram2d(channel_array,total_energy_array,bins=[xrange,yrange])
    HISTO_ENERGY_A=np.histogram2d(channel_array,energy_A_array,bins=[xrange,yrange])
    HISTO_ENERGY_B=np.histogram2d(channel_array,energy_B_array,bins=[xrange,yrange])
    yrange=np.arange(config.nb_of_pixels_per_tube+1)-0.5
    HISTO2D=np.histogram2d(channel_array,position_array,bins=[xrange,yrange])
    HISTO2D[0],HISTO_ENERGY[0],HISTO_ENERGY_A[0],HISTO_ENERGY_B[0]
    energy_vs_2D_pos_array=np.zeros([config.det.nb_of_tubes,config.nb_of_pixels_per_tube])
    counts_vs_2D_pos_array=np.zeros([config.det.nb_of_tubes,config.nb_of_pixels_per_tube])
    np.add.at(energy_vs_2D_pos_array,(channel_array,position_array),total_energy_array)
    np.add.at(counts_vs_2D_pos_array,(channel_array,position_array),1)
    PH_vs_position=np.divide(energy_vs_2D_pos_array,counts_vs_2D_pos_array,out=np.zeros_like(energy_vs_2D_pos_array),where=counts_vs_2D_pos_array>0)
    # Accumulation of the histograms shared with the plots (this function runs in the read-out
    # thread : everything above works on local arrays only, the lock is taken here and released
    # immediately so that the read-out is never slowed down by a plot refresh)
    with DATA_LOCK:
        COUNTS=COUNTS+np.sum(HISTO2D[0])
        IM=IM+HISTO2D[0]
        PHS=PHS+HISTO_ENERGY[0]
        PHS_A=PHS_A+HISTO_ENERGY_A[0]
        PHS_B=PHS_B+HISTO_ENERGY_B[0]
        PH_VS_POSITION=PH_VS_POSITION+PH_vs_position
        if LIST_SAVING_ENABLED:
            # Create a 2D array with 4 columns
            combined_array = np.column_stack((timestamp_array,channel_array,energy_A_array ,energy_B_array))
            # Convert to list and append multiple times
            LIST_DATA.extend(combined_array.tolist())
    return buffer_read_time,int(np.size(valid_array))

def data_reader_loop(stop_event):
    """Empty the digitizer buffers as fast as possible until stop_event is set.

    Runs in its own thread : the GIL is released during the SciSDK read and during the numpy
    histogramming, so the plot refresh of the GUI thread no longer stops the data flow.
    """
    global LAST_BUFFER_READ_TIME,DATA_READER_ERROR
    nb_of_empty_reads=0
    while not stop_event.is_set():
        try:
            buffer_read_time,nb_of_events=read_data()
        except Exception as error:
            DATA_READER_ERROR=error
            print('!!! Data read-out thread stopped : '+repr(error))
            return
        LAST_BUFFER_READ_TIME=buffer_read_time
        if nb_of_events:
            nb_of_empty_reads=0
        else:
            nb_of_empty_reads=nb_of_empty_reads+1
            if nb_of_empty_reads>10:
                # Read-out is non-blocking : when nothing comes any more, back off instead of
                # polling flat out, otherwise the polling eats a full CPU core and slows the GUI
                # down. A single empty buffer is never waited on, so no count rate is lost.
                stop_event.wait(10E-3)

def start_data_reader_thread():
    global DATA_READER_THREAD,DATA_READER_STOP_EVENT,DATA_READER_ERROR,LAST_BUFFER_READ_TIME
    stop_data_reader_thread()
    DATA_READER_ERROR=None
    LAST_BUFFER_READ_TIME=time.time()
    DATA_READER_STOP_EVENT=threading.Event()
    DATA_READER_THREAD=threading.Thread(target=data_reader_loop,args=(DATA_READER_STOP_EVENT,),name='QDIV data read-out',daemon=True)
    DATA_READER_THREAD.start()

def stop_data_reader_thread():
    global DATA_READER_THREAD,DATA_READER_STOP_EVENT
    if DATA_READER_THREAD is not None:
        DATA_READER_STOP_EVENT.set()
        DATA_READER_THREAD.join(timeout=5)
        if DATA_READER_THREAD.is_alive():
            print('!!! Data read-out thread did not stop within 5s')
        DATA_READER_THREAD=None

def purge_buffers(nb_of_reads=20):
    [read_data() for n in range(nb_of_reads)]


def update_acquisition_projection_plots(data, x_title):
    update_scope_plot(
        ACQ_X_PROJECTION_PLOT,
        np.arange(data.shape[1]),
        [np.sum(data, axis=0)],
        'X projection',
        x_title,
        'Summed intensity',
    )
    update_scope_plot(
        ACQ_Y_PROJECTION_PLOT,
        np.arange(1, data.shape[0] + 1),
        [np.sum(data, axis=1)],
        'Y projection',
        'Tube number',
        'Summed intensity',
    )


def get_acquisition_image_color_range(image_data, minimum_percent, maximum_percent):
    finite_values = np.asarray(image_data, dtype=float)
    finite_values = finite_values[np.isfinite(finite_values)]
    if finite_values.size == 0:
        return None, None

    minimum = float(np.min(finite_values))
    maximum = float(np.max(finite_values))
    if minimum == maximum:
        return None, None
    value_range = maximum - minimum
    return (
        minimum + value_range * minimum_percent / 100,
        minimum + value_range * maximum_percent / 100,
    )


def get_acquisition_phs_weighted_means(spectra):
    spectra = np.asarray(spectra, dtype=float)
    bin_numbers = np.arange(spectra.shape[1])
    total_counts = np.sum(spectra, axis=1)
    weighted_counts = np.sum(spectra * bin_numbers, axis=1)
    return np.divide(
        weighted_counts,
        total_counts,
        out=np.full(total_counts.shape, np.nan, dtype=float),
        where=total_counts > 0,
    )


def get_acquisition_phs_mean_deviations(spectra):
    weighted_means = get_acquisition_phs_weighted_means(spectra)
    valid_means = weighted_means[np.isfinite(weighted_means)]
    mean_pulse_height = np.mean(valid_means) if valid_means.size else 0
    if mean_pulse_height <= 0:
        return np.full(weighted_means.shape, np.nan, dtype=float)
    return (weighted_means - mean_pulse_height) / mean_pulse_height * 100


def create_acquisition_phs_mean_plot(spectra, show_mean_deviation=False):
    weighted_means = get_acquisition_phs_weighted_means(spectra)
    if show_mean_deviation:
        plotted_values = get_acquisition_phs_mean_deviations(spectra)
        y_title = 'Percentage deviation [%]'
        title = 'Percentage deviation of mean pulse height'
    else:
        plotted_values = weighted_means
        y_title = 'Mean pulse height [bin]'
        title = 'Mean pulse height per tube'

    figure = px.line(
        x=np.arange(1, plotted_values.size + 1),
        y=plotted_values,
        markers=True,
        labels={'x': 'Tube number', 'y': y_title},
    )
    figure.update_layout(
        title={'text': title, 'x': 0.5},
        showlegend=False,
    )
    if show_mean_deviation:
        figure.add_hline(y=0, line_dash='dash', line_color='#94a3b8')
    return figure


def update_acquisition_figures():
    global IM,PHS,PHS_A,PHS_B,COUNTS,LIST_DATA,ELAPSED_TIME,PH_VS_POSITION
    # Snapshot of the histograms being filled by the read-out thread : the figures are then
    # built outside of the lock, so plotting never blocks the read-out
    with DATA_LOCK:
        IM_snapshot=IM.copy()
        PHS_snapshot=PHS.copy()
        PHS_A_snapshot=PHS_A.copy()
        PHS_B_snapshot=PHS_B.copy()
        PH_VS_POSITION_snapshot=PH_VS_POSITION.copy()
        COUNTS_snapshot=COUNTS

    match log_checkbox.value:
        case False:
            IM_fig=IM_snapshot
            PHS_fig=PHS_snapshot
            PH_vs_position_fig=PH_VS_POSITION_snapshot
        case True:
            IM_fig=np.log(np.where(IM_snapshot > 0, IM_snapshot, np.nan))
            PHS_fig=np.log(np.where(PHS_snapshot > 0, PHS_snapshot, np.nan))
            PH_vs_position_fig=np.log(np.where(PH_VS_POSITION_snapshot > 0, PH_VS_POSITION_snapshot, np.nan))

    color_label = 'Log intensity' if log_checkbox.value else 'Intensity'

    counts_per_second = f"{float(COUNTS_snapshot/ELAPSED_TIME):.2f} counts/s"
    total_counts = f"{int(COUNTS_snapshot)} counts"
    acq_counts_per_second_label.text = counts_per_second
    acq_total_counts_label.text = total_counts
    show_phs_deviation_range = (
        acq_fig_selec_toggle.value == 'Pulse Height Spectra'
        and acq_phs_mean_plot.visible
        and acq_phs_mean_deviation_checkbox.value
    )
    acq_phs_mean_options_row.set_visibility(
        acq_fig_selec_toggle.value == 'Pulse Height Spectra'
        and acq_phs_mean_plot.visible
    )
    acq_phs_deviation_box.set_visibility(show_phs_deviation_range)
    if show_phs_deviation_range:
        deviations = get_acquisition_phs_mean_deviations(PHS_snapshot)
        finite_deviations = deviations[np.isfinite(deviations)]
        if finite_deviations.size:
            acq_phs_deviation_range_label.text = (
                f'{np.min(finite_deviations):+.1f}% / {np.max(finite_deviations):+.1f}%'
            )
        else:
            acq_phs_deviation_range_label.text = '-- / --'

    preserved_acq_axis_ranges = {}
    if ACQ_FIG1.figure.layout.uirevision == acq_fig_selec_toggle.value:
        for axis in ('x', 'y'):
            axis_layout = getattr(ACQ_FIG1.figure.layout, f'{axis}axis')
            if axis_layout.range is not None and axis_layout.autorange is False:
                preserved_acq_axis_ranges[axis] = tuple(axis_layout.range)

    if acq_fig_selec_toggle.value != 'Pulse Height Spectra':
        acq_phs_lines_plot.set_visibility(False)
        acq_phs_lines_button.text = 'Plot all spectra'
        acq_phs_mean_plot.set_visibility(False)
        acq_phs_mean_button.text = 'Mean pulse height per tube'
        acq_phs_mean_options_row.set_visibility(False)

    match acq_fig_selec_toggle.value:
        case 'Image':
            acquisition_2d_view.set_visibility(True)
            image_zmin, image_zmax = get_acquisition_image_color_range(
                IM_fig,
                acq_intensity_min.value,
                acq_intensity_max.value,
            )
            ACQ_FIG1.figure=px.imshow(
                IM_fig,
                x=np.arange(IM_fig.shape[1]),
                y=np.arange(1, IM_fig.shape[0] + 1),
                aspect=config.det.aspect_ratio,
                labels=dict(x="X channel", y="Y channel", color=color_label),
                zmin=image_zmin,
                zmax=image_zmax,
            )
            ACQ_FIG1.figure.update_layout(
                uirevision=acq_fig_selec_toggle.value,
            )
            ACQ_FIG1.figure.update_xaxes(title='Tube length (a.u.)')
            ACQ_FIG1.figure.update_yaxes(title='Tube number')
            for axis, axis_range in preserved_acq_axis_ranges.items():
                ACQ_FIG1.figure.update_layout(
                    **{f'{axis}axis': {'range': axis_range, 'autorange': False}}
                )
            update_acquisition_projection_plots(IM_snapshot, 'Tube length (a.u.)')
            ACQ_FIG1.update()
        case 'Pulse Height Spectra':
            acquisition_2d_view.set_visibility(True)
            image_zmin, image_zmax = get_acquisition_image_color_range(
                PHS_fig,
                acq_intensity_min.value,
                acq_intensity_max.value,
            )
            ACQ_FIG1.figure=px.imshow(
                PHS_fig,
                x=np.arange(PHS_fig.shape[1]),
                y=np.arange(1, PHS_fig.shape[0] + 1),
                aspect=config.det.aspect_ratio,
                labels=dict(x="X channel", y="Y channel", color=color_label),
                zmin=image_zmin,
                zmax=image_zmax,
            )
            ACQ_FIG1.figure.update_layout(
                uirevision=acq_fig_selec_toggle.value,
            )
            ACQ_FIG1.figure.update_xaxes(title='Bins')
            ACQ_FIG1.figure.update_yaxes(title='Tube number')
            for axis, axis_range in preserved_acq_axis_ranges.items():
                ACQ_FIG1.figure.update_layout(
                    **{f'{axis}axis': {'range': axis_range, 'autorange': False}}
                )
            update_acquisition_projection_plots(PHS_snapshot, 'Bins')
            ACQ_FIG1.update()
            if acq_phs_lines_plot.visible:
                update_scope_plot(
                    acq_phs_lines_plot,
                    range(PHS_fig.shape[1]),
                    PHS_fig,
                    'All tube pulse height spectra',
                    'Bins',
                    color_label,
                )
            if acq_phs_mean_plot.visible:
                acq_phs_mean_plot.figure = create_acquisition_phs_mean_plot(
                    PHS_snapshot,
                    acq_phs_mean_deviation_checkbox.value,
                )
                acq_phs_mean_plot.update()
        case 'Single tube':
            acquisition_2d_view.set_visibility(False)
            clear_single_tube_gaussian_roi()
            tube_index = int(tube_number.value - 1)
            update_scope_plot(
                ACQ_FIG2,
                range(config.nb_of_pixels_per_tube),
                [IM_snapshot[tube_index, :]],
                "Counts",
                "Tube length (a.u.)",
                "Counts",
            )
            update_scope_plot(
                ACQ_FIG3,
                range(config.nb_of_bins_in_spectrum),
                [
                    PHS_snapshot[tube_index, :],
                    PHS_A_snapshot[tube_index, :],
                    PHS_B_snapshot[tube_index, :],
                ],
                "Pulse Height Spectra",
                "Bins",
                "Counts",
            )
            #TODO : log for 1D plots
            ACQ_FIG1.update()
        case 'Pulse height vs position':
            acquisition_2d_view.set_visibility(True)
            image_zmin, image_zmax = get_acquisition_image_color_range(
                PH_vs_position_fig,
                acq_intensity_min.value,
                acq_intensity_max.value,
            )
            ACQ_FIG1.figure=px.imshow(
                PH_vs_position_fig,
                x=np.arange(PH_vs_position_fig.shape[1]),
                y=np.arange(1, PH_vs_position_fig.shape[0] + 1),
                aspect=config.det.aspect_ratio,
                labels=dict(x="X channel", y="Y channel", color=color_label),
                zmin=image_zmin,
                zmax=image_zmax,
            )
            ACQ_FIG1.figure.update_layout(
                uirevision=acq_fig_selec_toggle.value,
            )
            ACQ_FIG1.figure.update_xaxes(title='Tube length [a.u.]')
            ACQ_FIG1.figure.update_yaxes(title='Tube number')
            for axis, axis_range in preserved_acq_axis_ranges.items():
                ACQ_FIG1.figure.update_layout(
                    **{f'{axis}axis': {'range': axis_range, 'autorange': False}}
                )
            update_acquisition_projection_plots(PH_VS_POSITION_snapshot, 'Tube length [a.u.]')
            ACQ_FIG1.update()           

def save_acquisition_files():
            fullPath=path.value+'/'+subpath.value
            if os.path.isfile(fullPath+'/'+'idx.txt'):
                fileIndex = np.loadtxt(fullPath+'/'+'idx.txt', dtype='int16')
                fileIndex = fileIndex+1
            else:
                fileIndex = 1

            np.savetxt(fullPath+'/'+'idx.txt',np.array([fileIndex], np.int32), fmt="%05d")

            dataFile=fullPath+'/'+'image'+'_'+str("%05d" % fileIndex)+'.txt'
            np.savetxt(dataFile, IM , fmt='%i')
            dataFile=fullPath+'/'+'PHS'+'_'+str("%05d" % fileIndex)+'.txt'
            np.savetxt(dataFile, PHS , fmt='%i')
            dataFile=fullPath+'/'+'PH_vs_position'+'_'+str("%05d" % fileIndex)+'.txt'
            np.savetxt(dataFile, PH_VS_POSITION , fmt='%i')

            acq_fig_selec_toggle.value='Image'
            update_acquisition_figures()
            dataFile=fullPath+'/'+'image'+'_'+str("%05d" % fileIndex)+'.pdf'
            ACQ_FIG1.figure.write_image(dataFile)  
            acq_fig_selec_toggle.value='Pulse Height Spectra'
            update_acquisition_figures()
            dataFile=fullPath+'/'+'PHS'+'_'+str("%05d" % fileIndex)+'.pdf'
            ACQ_FIG1.figure.write_image(dataFile) 
            acq_fig_selec_toggle.value='Pulse height vs position'
            update_acquisition_figures()
            dataFile=fullPath+'/'+'PH_vs_position'+'_'+str("%05d" % fileIndex)+'.pdf'
            ACQ_FIG1.figure.write_image(dataFile) 

            if list_saving_checkbox.value:
                dataFile=fullPath+'/'+'list_data'+'_'+str("%05d" % fileIndex)+'.txt'
                if len(LIST_DATA) >= 1:
                    np.savetxt(dataFile, np.array(LIST_DATA), fmt=['%.9f', '%i', '%i', '%i'])
                else:
                    np.savetxt(dataFile,[])

            ui.notification("Plots saved in .txt and .pdf formats",timeout=1)

            if config.chatty:
                print('### Traces saved in : ' + dataFile)

async def start_acquisition():
    global IM,PHS,PHS_A,PHS_B,COUNTS,LIST_DATA,ELAPSED_TIME,GAIN_MAP,LIST_SAVING_ENABLED
    print("Acquisition started")
    ui.update()

    registers_table_update()
    digitizer.set_registers(table)
    digitizer.start_data_read_out()
    digitizer.stop_data_read_out()
    digitizer.configure_data_read_out()
    reset_acquisition_variables()
    LIST_SAVING_ENABLED=list_saving_checkbox.value # the read-out thread must not read the GUI
    await run.io_bound(purge_buffers) # Dummy read-outs to purge buffers
    notif = ui.notification(timeout=None,spinner=True,position="bottom-left")
    nIm=0
    if startToggleButton._state:
        while nIm < (np.int32(repetitions.value)) and startToggleButton._state==1 and DATA_READER_ERROR is None:
            frameNb = 1
            reset_acquisition_variables()
            LIST_SAVING_ENABLED=list_saving_checkbox.value
            start_time=digitizer.start_data_read_out()
            # The buffers are emptied by a dedicated thread : the plot refresh below runs in
            # parallel with the read-out instead of stopping it (the count rate was lost during
            # every figure update)
            start_data_reader_thread()
            while time.time() < start_time  + expT.value and startToggleButton._state==1:
                if startToggleButton._state:
                    await asyncio.sleep(max(0,start_time+frameNb*(config.GUI_refresh_period)-time.time()))
                    ELAPSED_TIME=max(LAST_BUFFER_READ_TIME-start_time,1E-3)
                    update_acquisition_figures()
                    if not live_mode_switch.value:
                        notif.message = 'Acquisition : '+ str(nIm+1)+ '/'+str(np.int32(repetitions.value)) + ' ; Exposure time : ' + str(np.int16(time.time()-start_time ))+'s/'+str(np.int16(expT.value))+'s'
                    frameNb = frameNb+1
                    if DATA_READER_ERROR is not None:
                        ui.notify('Data read-out stopped : '+repr(DATA_READER_ERROR),type='negative')
                        break
            await run.io_bound(stop_data_reader_thread)
            stop_time=digitizer.stop_data_read_out()
            await run.io_bound(purge_buffers)
            ELAPSED_TIME=stop_time-start_time
            update_acquisition_figures()
            nIm=nIm+1
            if plots_saving_checkbox.value and startToggleButton._state:
                check_data_folder(path.value+subpath.value )
                save_acquisition_files()

    else:
        pass
    stop_data_reader_thread()
    notif.dismiss()
    ui.update
    return

async def live_mode():
    if not live_mode_switch.value and startToggleButton._state:
        await startToggleButton.toggle()

    while live_mode_switch.value:
        acq_Trigger_Thresh.set_visibility(False)
        startToggleButton.set_visibility(False)
        repetitions.set_visibility(False)
        plots_saving_checkbox.set_visibility(False)
        ui.update()
        await startToggleButton.toggle()
    startToggleButton.set_visibility(True)
    repetitions.set_visibility(True)
    plots_saving_checkbox.set_visibility(True)
    acq_Trigger_Thresh.set_visibility(True)

######################################################################
# Oscilloscope
######################################################################

def create_scope_line_figure(x, series, series_names, title, x_title, y_title):
    data = {'x': x}
    for name, values in zip(series_names, series):
        data[name] = values
    figure = px.line(
        data,
        x='x',
        y=series_names,
        labels={'x': x_title, 'value': y_title, 'variable': 'Channel'},
    )
    figure.update_layout(title={'text': title, 'x': 0.5})
    return figure


def update_scope_plot(plot, x, series, title, x_title, y_title):
    x_values = np.asarray(x)
    for trace, values in zip(plot.figure.data, series):
        trace.x = x_values
        trace.y = values
    plot.figure.update_layout(
        title={'text': title, 'x': 0.5},
        xaxis_title=x_title,
        yaxis_title=y_title,
    )
    plot.update()


def update_single_tube_gaussian_units():
    factor = pixels_per_mm_input.value
    center = gaussian_center_pixels.value
    fwhm = gaussian_fwhm_pixels.value
    if factor is None or center is None or fwhm is None:
        gaussian_center_mm.value = None
        gaussian_fwhm_mm.value = None
        return
    if not np.isfinite(factor) or factor <= 0:
        gaussian_center_mm.value = None
        gaussian_fwhm_mm.value = None
        ui.notify('Pixels per mm must be positive', type='warning')
        return
    gaussian_center_mm.value = center / factor
    gaussian_fwhm_mm.value = fwhm / factor


def clear_single_tube_gaussian_fit():
    if len(ACQ_FIG2.figure.data) > 1:
        ACQ_FIG2.figure.data[1].visible = False
        ACQ_FIG2.update()
    gaussian_center_pixels.value = None
    gaussian_fwhm_pixels.value = None
    update_single_tube_gaussian_units()


def clear_single_tube_gaussian_roi():
    global SINGLE_TUBE_GAUSSIAN_ROI
    clear_single_tube_gaussian_fit()
    SINGLE_TUBE_GAUSSIAN_ROI = None
    ACQ_FIG2.figure.update_layout(shapes=[])
    gaussian_roi_label.text = 'Drag on the plot to choose a fit ROI; otherwise all pixels are used.'
    ACQ_FIG2.update()


def handle_single_tube_gaussian_roi_selection(event):
    global SINGLE_TUBE_GAUSSIAN_ROI
    selection = event.args or {}
    selection_range = selection.get('range') or {}
    x_range = selection_range.get('x')
    if x_range is not None and len(x_range) == 2:
        roi_min, roi_max = sorted(float(value) for value in x_range)
    else:
        points = selection.get('points', [])
        selected_x = [
            float(point['x'])
            for point in points
            if point.get('x') is not None and np.isfinite(point['x'])
        ]
        if len(selected_x) < 2:
            ui.notify('Drag across the plot to select a fit ROI', type='warning')
            return
        roi_min, roi_max = min(selected_x), max(selected_x)

    if not np.isfinite(roi_min) or not np.isfinite(roi_max) or roi_min >= roi_max:
        ui.notify('The fit ROI must span a nonzero pixel range', type='warning')
        return

    clear_single_tube_gaussian_fit()
    SINGLE_TUBE_GAUSSIAN_ROI = (roi_min, roi_max)
    ACQ_FIG2.figure.update_layout(shapes=[
        {
            'type': 'line',
            'x0': roi_min,
            'x1': roi_min,
            'xref': 'x',
            'y0': 0,
            'y1': 1,
            'yref': 'paper',
            'line': {'color': 'blue', 'dash': 'dash', 'width': 2},
            'name': 'gaussian-fit-roi-min',
        },
        {
            'type': 'line',
            'x0': roi_max,
            'x1': roi_max,
            'xref': 'x',
            'y0': 0,
            'y1': 1,
            'yref': 'paper',
            'line': {'color': 'blue', 'dash': 'dash', 'width': 2},
            'name': 'gaussian-fit-roi-max',
        },
    ])
    gaussian_roi_label.text = f'Fit ROI: {roi_min:.1f} - {roi_max:.1f} px'
    ACQ_FIG2.update()


def fit_single_tube_gaussian():
    trace = ACQ_FIG2.figure.data[0]
    x = np.asarray(trace.x, dtype=float)
    y = np.asarray(trace.y, dtype=float)
    valid = np.isfinite(x) & np.isfinite(y) & (y > 0)
    if SINGLE_TUBE_GAUSSIAN_ROI is not None:
        roi_min, roi_max = SINGLE_TUBE_GAUSSIAN_ROI
        valid &= (x >= roi_min) & (x <= roi_max)
    if np.count_nonzero(valid) < 3 or np.unique(x[valid]).size < 3:
        ui.notify('Gaussian fit requires at least three positive bins', type='warning')
        clear_single_tube_gaussian_fit()
        return

    fit_x_data = x[valid]
    fit_y_data = y[valid]
    x_origin = fit_x_data[np.argmax(fit_y_data)]
    try:
        coefficients = np.polyfit(
            fit_x_data - x_origin,
            np.log(fit_y_data),
            2,
        )
    except np.linalg.LinAlgError:
        ui.notify('Gaussian fit could not be calculated', type='warning')
        clear_single_tube_gaussian_fit()
        return

    quadratic, linear, _ = coefficients
    if not np.isfinite(quadratic) or quadratic >= 0:
        ui.notify('The data does not produce a Gaussian peak fit', type='warning')
        clear_single_tube_gaussian_fit()
        return

    sigma = np.sqrt(-1 / (2 * quadratic))
    center = x_origin - linear / (2 * quadratic)
    fwhm = 2 * np.sqrt(2 * np.log(2)) * sigma
    if (
        not np.isfinite(center)
        or not np.isfinite(fwhm)
        or center < np.min(fit_x_data)
        or center > np.max(fit_x_data)
    ):
        ui.notify('Gaussian fit returned invalid parameters', type='warning')
        clear_single_tube_gaussian_fit()
        return

    fit_x = np.linspace(np.min(fit_x_data), np.max(fit_x_data), max(200, len(fit_x_data)))
    with np.errstate(over='ignore', invalid='ignore'):
        fit_y = np.exp(np.polyval(coefficients, fit_x - x_origin))
    if not np.all(np.isfinite(fit_y)):
        ui.notify('Gaussian fit returned invalid values', type='warning')
        clear_single_tube_gaussian_fit()
        return

    if len(ACQ_FIG2.figure.data) > 1:
        fit_trace = ACQ_FIG2.figure.data[1]
        fit_trace.x = fit_x
        fit_trace.y = fit_y
        fit_trace.visible = True
    else:
        ACQ_FIG2.figure.add_scatter(
            x=fit_x,
            y=fit_y,
            mode='lines',
            name='Gaussian fit',
            line={'color': 'red', 'dash': 'dash', 'width': 2},
        )

    gaussian_center_pixels.value = float(center)
    gaussian_fwhm_pixels.value = float(fwhm)
    update_single_tube_gaussian_units()
    ACQ_FIG2.update()


def set_single_tube_spectrum_channels(plot, visible_channels):
    plot.figure.update_layout(legend=dict(itemclick=False, itemdoubleclick=False))
    for trace, visible in zip(plot.figure.data, visible_channels):
        trace.visible = visible
    plot.update()


def set_scope_channel_visibility(plot, channel_index, enabled):
    plot.figure.data[channel_index].visible = True if enabled else 'legendonly'
    plot.update()


def add_scope_channel_controls(
    plot,
    visibility_toggle=None,
    visible_value=None,
    axis_limits_callback=None,
    extra_control_factory=None,
):
    plot.figure.update_layout(legend=dict(itemclick=False, itemdoubleclick=False))
    controls = ui.row().classes('w-full no-wrap justify-center')
    if visibility_toggle is not None and visible_value is not None:
        controls.bind_visibility_from(visibility_toggle, 'value', lambda value: value == visible_value)

    extra_control = None
    with controls:
        ui.checkbox(
            'Ch A',
            value=True,
            on_change=lambda event: set_scope_channel_visibility(plot, 0, event.value),
        )
        ui.checkbox(
            'Ch B',
            value=True,
            on_change=lambda event: set_scope_channel_visibility(plot, 1, event.value),
        )
        if extra_control_factory is not None:
            extra_control = extra_control_factory()
        if axis_limits_callback is not None:
            ui.button(
                'Axis limits',
                icon='tune',
                on_click=axis_limits_callback,
            ).props('dense outline')
    return extra_control


def reset_scope_noise_spectra():
    global NOISE_SPECTRUM_FREQUENCIES, NOISE_SPECTRUM_INPUT, NOISE_SPECTRUM_OUTPUT
    sample_interval = digitizer.sampling_rate * (int(decimation_factor.value) + 1)
    NOISE_SPECTRUM_FREQUENCIES = np.fft.rfftfreq(
        digitizer.custom_packet_buffer_size,
        d=sample_interval,
    )[1:]
    NOISE_SPECTRUM_INPUT = np.zeros((2, len(NOISE_SPECTRUM_FREQUENCIES)))
    NOISE_SPECTRUM_OUTPUT = np.zeros_like(NOISE_SPECTRUM_INPUT)

    if 'noise_spectrum_plot_vin' in globals():
        update_scope_plot(
            noise_spectrum_plot_vin,
            NOISE_SPECTRUM_FREQUENCIES,
            NOISE_SPECTRUM_INPUT,
            "Filter input noise spectra",
            "Frequency [Hz]",
            "Power",
        )
        update_scope_plot(
            noise_spectrum_plot_vout,
            NOISE_SPECTRUM_FREQUENCIES,
            NOISE_SPECTRUM_OUTPUT,
            "Filter output noise spectra",
            "Frequency [Hz]",
            "Power",
        )


def accumulate_scope_noise_spectra(analog_traces):
    global NOISE_SPECTRUM_FREQUENCIES, NOISE_SPECTRUM_INPUT, NOISE_SPECTRUM_OUTPUT
    sample_interval = digitizer.sampling_rate * (int(decimation_factor.value) + 1)
    frequencies = np.fft.rfftfreq(len(analog_traces[0]), d=sample_interval)[1:]
    spectra = np.asarray([
        np.abs(np.fft.rfft(trace))[1:] ** 2
        for trace in analog_traces[:4]
    ])

    if not np.array_equal(frequencies, NOISE_SPECTRUM_FREQUENCIES):
        NOISE_SPECTRUM_FREQUENCIES = frequencies
        NOISE_SPECTRUM_INPUT = np.zeros_like(spectra[:2])
        NOISE_SPECTRUM_OUTPUT = np.zeros_like(spectra[2:])

    NOISE_SPECTRUM_INPUT += spectra[:2]
    NOISE_SPECTRUM_OUTPUT += spectra[2:]

    if stats_or_spectra_toggle.value == 'Noise spectrum':
        update_scope_plot(
            noise_spectrum_plot_vin,
            NOISE_SPECTRUM_FREQUENCIES,
            NOISE_SPECTRUM_INPUT,
            "Filter input noise spectra",
            "Frequency [Hz]",
            "Power",
        )
        update_scope_plot(
            noise_spectrum_plot_vout,
            NOISE_SPECTRUM_FREQUENCIES,
            NOISE_SPECTRUM_OUTPUT,
            "Filter output noise spectra",
            "Frequency [Hz]",
            "Power",
        )


def update_scope_axis_range(plot, axis, min_input, max_input):
    minimum = min_input.value
    maximum = max_input.value
    if minimum is not None and maximum is not None and minimum >= maximum:
        ui.notify(f'{axis.upper()} minimum must be less than maximum', type='warning')
        return

    axis_name = f'{axis}axis'
    if minimum is None or maximum is None:
        plot.figure.update_layout(**{axis_name: {'autorange': True}})
    else:
        axis_layout = getattr(plot.figure.layout, axis_name)
        axis_range = [minimum, maximum]
        if axis_layout.type == 'log':
            if minimum <= 0 or maximum <= 0:
                ui.notify(f'{axis.upper()} limits must be positive for a log scale', type='warning')
                return
            axis_range = np.log10(axis_range).tolist()
        plot.figure.update_layout(**{axis_name: {'range': axis_range, 'autorange': False}})
    plot.update()


def set_plot_y_scale(plot, logarithmic):
    plot.figure.update_yaxes(
        type='log' if logarithmic else 'linear',
        autorange=True,
        range=None,
    )
    for trace in plot.figure.data:
        if trace.name in ('Ch A', 'Ch B'):
            trace.mode = 'lines+markers' if logarithmic else 'lines'
            if logarithmic:
                trace.marker.size = 4
    plot.update()


def auto_adjust_scope_axis_ranges(plot, x_min_input, x_max_input, y_min_input, y_max_input):
    x_min_input.value = None
    x_max_input.value = None
    y_min_input.value = None
    y_max_input.value = None
    update_scope_axis_range(plot, 'x', x_min_input, x_max_input)
    update_scope_axis_range(plot, 'y', y_min_input, y_max_input)


def get_scope_axis_limits(plot, axis):
    axis_layout = getattr(plot.figure.layout, f'{axis}axis')
    if axis_layout.range is not None and axis_layout.autorange is not True:
        if axis_layout.type == 'log':
            return tuple(float(10 ** value) for value in axis_layout.range)
        return axis_layout.range[0], axis_layout.range[1]

    values = []
    for trace in plot.figure.data:
        if trace.visible is False or trace.visible == 'legendonly':
            continue
        trace_values = getattr(trace, axis)
        if trace_values is not None:
            trace_values = np.asarray(trace_values, dtype=float).ravel()
            if axis_layout.type == 'log':
                trace_values = trace_values[trace_values > 0]
            values.extend(trace_values)

    finite_values = np.asarray(values, dtype=float)
    finite_values = finite_values[np.isfinite(finite_values)]
    if finite_values.size == 0:
        return None, None

    minimum = float(np.min(finite_values))
    maximum = float(np.max(finite_values))
    if minimum == maximum:
        if axis_layout.type == 'log':
            return minimum / 1.05, maximum * 1.05
        padding = max(abs(minimum) * 0.05, 1.0)
        return minimum - padding, maximum + padding
    return minimum, maximum


def open_scope_axis_dialog(dialog, plot, x_min_input, x_max_input, y_min_input, y_max_input):
    x_min_input.value, x_max_input.value = get_scope_axis_limits(plot, 'x')
    y_min_input.value, y_max_input.value = get_scope_axis_limits(plot, 'y')
    enable_axis_limit_dialog_drag()
    dialog.open()


def enable_axis_limit_dialog_drag():
    ui.run_javascript("""
        if (window.axisLimitDialogDragInstalled) return;
        window.axisLimitDialogDragInstalled = true;
        document.addEventListener('pointerdown', (event) => {
            if (event.button !== 0) return;
            const handle = event.target.closest('.axis-limit-dialog-handle');
            const card = handle?.closest('.axis-limit-dialog');
            if (!card) return;

            const rect = card.getBoundingClientRect();
            const offsetX = Number(card.dataset.dragX || 0);
            const offsetY = Number(card.dataset.dragY || 0);
            const baseLeft = rect.left - offsetX;
            const baseTop = rect.top - offsetY;
            const startX = event.clientX;
            const startY = event.clientY;

            event.preventDefault();
            const move = (moveEvent) => {
                const minX = -baseLeft;
                const minY = -baseTop;
                const maxX = Math.max(minX, window.innerWidth - rect.width - baseLeft);
                const maxY = Math.max(minY, window.innerHeight - rect.height - baseTop);
                const dragX = Math.min(maxX, Math.max(minX, offsetX + moveEvent.clientX - startX));
                const dragY = Math.min(maxY, Math.max(minY, offsetY + moveEvent.clientY - startY));
                card.dataset.dragX = dragX;
                card.dataset.dragY = dragY;
                card.style.transform = `translate(${dragX}px, ${dragY}px)`;
            };
            const stop = () => {
                document.removeEventListener('pointermove', move);
                document.removeEventListener('pointerup', stop);
                document.removeEventListener('pointercancel', stop);
            };
            document.addEventListener('pointermove', move);
            document.addEventListener('pointerup', stop, {once: true});
            document.addEventListener('pointercancel', stop, {once: true});
        });
    """)


def toggle_scope_statistics_dialog(dialog, event):
    if event.value:
        enable_axis_limit_dialog_drag()
        dialog.open()
    else:
        dialog.close()


def update_scope_ratio_variance_display(
    stats,
    average_a_input,
    average_b_input,
    result_input,
    sigma_input,
    fwhm_input,
    position_resolution_input,
):
    average_a = average_a_input.value
    average_b = average_b_input.value
    average_sum = average_a + average_b if average_a is not None and average_b is not None else 0
    if average_sum == 0:
        result_input.value = None
        sigma_input.value = None
        fwhm_input.value = None
        position_resolution_input.text = 'Position resolution Δl/l: --'
        return

    variance_a, variance_b, covariance = stats
    variance = max(
        0.0,
        (
            average_b**2 * variance_a
            + average_a**2 * variance_b
            - 2 * average_a * average_b * covariance
        ) / average_sum**4,
    )
    sigma = math.sqrt(variance)
    fwhm = 2.35 * sigma
    result_input.value = round(variance, 6)
    sigma_input.value = round(sigma, 6)
    fwhm_input.value = round(fwhm, 6)
    position_resolution = round(fwhm * 100, 2)  # Convert to percentage
    position_resolution_input.text = (
        f'Position resolution Δl/l: {position_resolution:.2f}%'
    )


def close_scope_statistics_dialog(dialog, switch):
    switch.value = False
    dialog.close()


def create_plot_axis_dialog(plot, title):
    with ui.dialog() as dialog, ui.card().classes('w-80 axis-limit-dialog'):
        ui.label(title).classes('axis-limit-dialog-handle cursor-move select-none')
        with ui.row().classes('w-full no-wrap'):
            x_min_input = ui.number(
                label='X min',
                value=None,
                format='%.2f',
                on_change=lambda: update_scope_axis_range(
                    plot, 'x', x_min_input, x_max_input
                ),
            ).classes('w-1/2').props('dense')
            x_max_input = ui.number(
                label='X max',
                value=None,
                format='%.2f',
                on_change=lambda: update_scope_axis_range(
                    plot, 'x', x_min_input, x_max_input
                ),
            ).classes('w-1/2').props('dense')
        with ui.row().classes('w-full no-wrap'):
            y_min_input = ui.number(
                label='Y min',
                value=None,
                format='%.2f',
                on_change=lambda: update_scope_axis_range(
                    plot, 'y', y_min_input, y_max_input
                ),
            ).classes('w-1/2').props('dense')
            y_max_input = ui.number(
                label='Y max',
                value=None,
                format='%.2f',
                on_change=lambda: update_scope_axis_range(
                    plot, 'y', y_min_input, y_max_input
                ),
            ).classes('w-1/2').props('dense')
        with ui.row().classes('w-full justify-between'):
            ui.button(
                'Auto adjust',
                on_click=lambda: auto_adjust_scope_axis_ranges(
                    plot, x_min_input, x_max_input, y_min_input, y_max_input
                ),
            ).props('flat')
            ui.button('Close', on_click=dialog.close).props('flat')
    return lambda: open_scope_axis_dialog(
        dialog, plot, x_min_input, x_max_input, y_min_input, y_max_input
    )


def open_scope_phs_axis_dialog(dialog, plot, y_min_input, y_max_input):
    y_min_input.value, y_max_input.value = get_scope_axis_limits(plot, 'y')
    enable_axis_limit_dialog_drag()
    dialog.open()


def auto_adjust_scope_phs_axis_ranges(plot, x_min_input, x_max_input, y_min_input, y_max_input, x_max):
    x_min_input.value = 0
    x_max_input.value = x_max
    y_min_input.value = None
    y_max_input.value = None
    update_scope_spectra()
    update_scope_axis_range(plot, 'x', x_min_input, x_max_input)
    update_scope_axis_range(plot, 'y', y_min_input, y_max_input)


def update_scope_spectra():
    if not ANALOG_MAX_LIST:
        return
    if phs_min_vin.value >= phs_max_vin.value:
        ui.notify('Input spectrum minimum must be less than maximum', type='warning')
        return
    if phs_min_vout.value >= phs_max_vout.value:
        ui.notify('Output spectrum minimum must be less than maximum', type='warning')
        return

    analog_maxima = np.asarray(ANALOG_MAX_LIST)
    phs0, bins = np.histogram(
        analog_maxima[:, 0],
        range=(phs_min_vin.value, phs_max_vin.value),
        bins=512,
    )
    phs1, _ = np.histogram(
        analog_maxima[:, 1],
        range=(phs_min_vin.value, phs_max_vin.value),
        bins=512,
    )
    update_scope_plot(
        spectra_plot_vin,
        bins[:-1],
        [phs0, phs1],
        "Filter input pulse height spectrum (Tube "+str(tube_number.value)+')',
        "ADU",
        "Counts",
    )

    phs2, bins = np.histogram(
        analog_maxima[:, 2],
        range=(phs_min_vout.value, phs_max_vout.value),
        bins=512,
    )
    phs3, _ = np.histogram(
        analog_maxima[:, 3],
        range=(phs_min_vout.value, phs_max_vout.value),
        bins=512,
    )
    update_scope_plot(
        spectra_plot_vout,
        bins[:-1],
        [phs2, phs3],
        "Filter output pulse height spectrum (Tube "+str(tube_number.value)+')',
        "ADU",
        "Counts",
    )


def push_traces_line_plots(time_axis,analog_traces,digital_traces):
    global RMS_TABLE, OFFSET_TABLE, SCOPE_INPUT_VARIANCE_STATS, SCOPE_OUTPUT_VARIANCE_STATS
    update_scope_plot(
        analog_input_line_plot,
        time_axis,
        [
            analog_traces[0]*digitizer.mV_per_ADU-digitizer.ADC_input_range*1000/2,
            analog_traces[1]*digitizer.mV_per_ADU-digitizer.ADC_input_range*1000/2,
        ],
        "Filter input signals (Tube "+str(tube_number.value)+')',
        "Micro-seconds",
        "mV",
    )
    update_scope_plot(
        analog_output_line_plot,
        time_axis,
        [analog_traces[2], analog_traces[3]],
        "Filter output signals (Tube "+str(tube_number.value)+')',
        "Micro-seconds",
        "ADU",
    )
    
    if stats_or_spectra_toggle.value=='Digital signals':
        update_scope_plot(
            digital_line_plot,
            time_axis,
            [digital_traces[0], digital_traces[1], digital_traces[2], digital_traces[3]],
            "Digital signals",
            "Micro-seconds",
            "0/1",
        )

    if stats_or_spectra_toggle.value=='Statistics':
        rms_val_ch1.value=round(np.std(analog_traces[0]) * digitizer.mV_per_ADU, 2)
        rms_val_ch2.value=round(np.std(analog_traces[1]) * digitizer.mV_per_ADU, 2)
        rms_val_ch3.value=round(np.std(analog_traces[2]), 2)
        rms_val_ch4.value=round(np.std(analog_traces[3]), 2)

        mean_val_ch1.value=np.mean(analog_traces[0])*digitizer.mV_per_ADU-digitizer.ADC_input_range*1000/2
        mean_val_ch2.value=np.mean(analog_traces[1])*digitizer.mV_per_ADU-digitizer.ADC_input_range*1000/2
        mean_val_ch3.value=np.mean(analog_traces[2])
        mean_val_ch4.value=np.mean(analog_traces[3])

        input_channel_a = np.asarray(analog_traces[0])
        input_channel_b = np.asarray(analog_traces[1])
        input_scale_squared = digitizer.mV_per_ADU ** 2
        input_variance_a = np.var(input_channel_a) * input_scale_squared
        input_variance_b = np.var(input_channel_b) * input_scale_squared
        input_covariance = (
            np.mean(
                (input_channel_a - np.mean(input_channel_a))
                * (input_channel_b - np.mean(input_channel_b))
            ) * input_scale_squared
        )
        SCOPE_INPUT_VARIANCE_STATS = (input_variance_a, input_variance_b, input_covariance)
        variance_val_ch1.value = round(input_variance_a, 2)
        variance_val_ch2.value = round(input_variance_b, 2)
        covariance_val_ch1_ch2.value = round(input_covariance, 2)
        update_scope_ratio_variance_display(
            SCOPE_INPUT_VARIANCE_STATS,
            input_ratio_mean_a,
            input_ratio_mean_b,
            input_ratio_variance,
            input_ratio_sigma,
            input_ratio_fwhm,
            input_position_resolution,
        )

        output_channel_a = np.asarray(analog_traces[2])
        output_channel_b = np.asarray(analog_traces[3])
        output_variance_a = np.var(output_channel_a)
        output_variance_b = np.var(output_channel_b)
        output_covariance = (
            np.mean(
                (output_channel_a - np.mean(output_channel_a))
                * (output_channel_b - np.mean(output_channel_b))
            )
        )
        SCOPE_OUTPUT_VARIANCE_STATS = (output_variance_a, output_variance_b, output_covariance)
        variance_val_ch3.value = round(output_variance_a, 2)
        variance_val_ch4.value = round(output_variance_b, 2)
        covariance_val_ch3_ch4.value = round(output_covariance, 2)
        update_scope_ratio_variance_display(
            SCOPE_OUTPUT_VARIANCE_STATS,
            output_ratio_mean_a,
            output_ratio_mean_b,
            output_ratio_variance,
            output_ratio_sigma,
            output_ratio_fwhm,
            output_position_resolution,
        )

    accumulate_scope_noise_spectra(analog_traces)

    RMS_TABLE.append([rms_val_ch1.value,rms_val_ch2.value,rms_val_ch3.value,rms_val_ch4.value])
    OFFSET_TABLE.append([mean_val_ch1.value,mean_val_ch2.value,mean_val_ch3.value,mean_val_ch4.value])

def save_traces(combined_array):
    fullPath = os.path.join(traces_path.value, traces_subpath.value)
    traces_dir = os.path.join(fullPath, 'traces')

    # Create directory if it doesn't exist
    os.makedirs(traces_dir, exist_ok=True)

    idx_file = os.path.join(traces_dir, 'idx.txt')

    if os.path.isfile(idx_file):
        fileIndex = int(np.loadtxt(idx_file, dtype=np.int32))
        fileIndex += 1
    else:
        fileIndex = 1

    np.savetxt(
        idx_file,
        np.array([fileIndex], dtype=np.int32),
        fmt="%05d"
    )

    dataFile = os.path.join(
        traces_dir,
        f"trace_tube_{round(tube_number.value - 1)}_{fileIndex:05d}.txt"
    )

    np.savetxt(dataFile, combined_array, fmt='%i')

    if config.chatty:
        print('### Traces saved in: ' + dataFile)


def update_scope_notification(message, timeout):
    global SCOPE_NOTIFICATION
    normalized_message = message.strip().lower()
    is_no_trigger = normalized_message.startswith('no trigger')
    notification_type = 'negative' if is_no_trigger else None
    notification_color = 'red' if is_no_trigger else None
    if normalized_message in ('traces updated', 'traces are updated'):
        notification_color = 'grey-7'
    if SCOPE_NOTIFICATION is None:
        SCOPE_NOTIFICATION = ui.notification(
            message,
            timeout=timeout,
            group=False,
            spinner=True,
            position='bottom-left',
            type=notification_type,
            color=notification_color,
            on_dismiss=clear_scope_notification,
        )
    else:
        SCOPE_NOTIFICATION.message = message
        SCOPE_NOTIFICATION.timeout = timeout
        SCOPE_NOTIFICATION.type = notification_type
        SCOPE_NOTIFICATION.color = notification_color
        SCOPE_NOTIFICATION.update()


def update_digitizer_notification(connected):
    global DIGITIZER_NOTIFICATION
    digitizer_type = hardware_selec.value
    message = (
        f'{digitizer_type} digitizer connected'
        if connected
        else f'No connection to the {digitizer_type} digitizer'
    )
    notification_type = 'positive' if connected else 'negative'
    notification_color = 'green' if connected else 'red'
    if DIGITIZER_NOTIFICATION is None:
        DIGITIZER_NOTIFICATION = ui.notification(
            message,
            timeout=None,
            group=False,
            position='bottom-right',
            type=notification_type,
            color=notification_color,
        )
    else:
        DIGITIZER_NOTIFICATION.message = message
        DIGITIZER_NOTIFICATION.type = notification_type
        DIGITIZER_NOTIFICATION.color = notification_color
        DIGITIZER_NOTIFICATION.update()


async def check_digitizer_connection():
    global DIGITIZER_CONNECTION_ERROR
    if (
        config.debug_mode
        or DIGITIZER_CONNECTION_ERROR is not None
        or DIGITIZER_RECONNECT_IN_PROGRESS
        or startToggleButton._state
        or scope_switch.value
        or DATA_READER_THREAD is not None
    ):
        return

    connected = await run.io_bound(digitizer.check_connection, table)
    if not connected:
        DIGITIZER_CONNECTION_ERROR = digitizer.connection_error
        tabs.value = 'd'
        update_digitizer_notification(False)
    elif DIGITIZER_NOTIFICATION is None:
        update_digitizer_notification(True)


def clear_scope_notification():
    global SCOPE_NOTIFICATION
    SCOPE_NOTIFICATION = None


async def update_scope_traces():
    global TRACES_TO_SAVE_COUNTER,TRACES_COUNTER,RMS_TABLE, OFFSET_TABLE
    check_data_folder(traces_path.value+'/'+traces_subpath.value )
    registers_table_update()
    digitizer.set_registers(table)
    scope_settings={'tube_number':tube_number.value,'threshold_slider':scope_threshold_slider.value,'trigger_mode':scope_trigger_mode.value,'trig_ch':scope_trig_ch_button.options.index(scope_trig_ch_button.value),'decimation_factor':decimation_factor.value}
    [res_osc,analog_time_axis,analog_traces,digital_traces]=digitizer.read_scope_traces(scope_settings)
    if res_osc != 0:
        update_scope_notification('No trigger (check scope threshold)', UI_TIMER_REFRESH_PERIOD)
        # Returning ends this tick; the active timer invokes the callback again.
        return

    else:
        push_traces_line_plots(analog_time_axis,analog_traces,digital_traces)
        update_scope_notification('Traces updated', UI_TIMER_REFRESH_PERIOD)

        if not inv_spectra_switch_vin.value:
            ANALOG_MAX_LIST.append([np.max(analog_traces,1)[0],np.max(analog_traces,1)[1],np.max(analog_traces,1)[2],np.max(analog_traces,1)[3]])
        else:
            #ANALOG_MAX_LIST.append([np.min(analog_traces,1)[0],np.min(analog_traces,1)[1],np.min(analog_traces,1)[2],np.min(analog_traces,1)[3]])
            ANALOG_MAX_LIST.append([np.max(2**digitizer.ADC_bit_depth-analog_traces,1)[0],np.max(2**digitizer.ADC_bit_depth-analog_traces,1)[1],np.max(analog_traces,1)[2],np.max(analog_traces,1)[3]])
          

    
    if traces_autosave_checkbox.value:
        TRACES_TO_SAVE_COUNTER=TRACES_TO_SAVE_COUNTER+1 
        if TRACES_TO_SAVE_COUNTER<number_of_traces_input.value+1:
            combined_array = np.column_stack((analog_traces[0], analog_traces[1],analog_traces[2], analog_traces[3]))
            save_traces(combined_array)
            update_scope_notification("Saving traces", UI_TIMER_REFRESH_PERIOD*2)
        else:
            traces_autosave_checkbox.value=False
            scope_switch.value=False
            TRACES_TO_SAVE_COUNTER=0
            if spectra_autosave_checkbox.value:
                save_spectra()
        #ui.update()
    TRACES_COUNTER=TRACES_COUNTER+1
    
    # if stats_or_spectra_toggle.value=='A+B pulse height spectrum':
    #         (bins,phs)=digitizer.read_pulse_height_spectrum(tube_number.value)
    #         spectra_plot.push(bins, [phs])

    
    if stats_or_spectra_toggle.value == 'Pulse height spectra':
        update_scope_spectra()


######################################################################
# Electronic noise measurement
######################################################################

def fig_noise_and_offset_layout_vin(fig_noise_and_offset):
    fig_noise_and_offset[0].update_yaxes(title_text='mV rms')
    fig_noise_and_offset[1].update_yaxes(title_text='mV')
    fig_noise_and_offset[0].update_layout(title_text='Filter input', title_x=0.5)
    fig_noise_and_offset[1].update_layout(title_text='Filter input', title_x=0.5)
    for f in range(2):
        fig_noise_and_offset[f].update_xaxes(title_text='Tube number')
        series_names = ["Channel A", "Channel B"]
        for i, name in enumerate(series_names):
            fig_noise_and_offset[f].data[i].name = name
        fig_noise_and_offset[f].update_xaxes(
            tickmode="linear",   # graduations régulières
            tick0=0,              # première graduation
            dtick=1,              # pas de 1 unité
            tickformat="d"       # affichage sans décimales
        )
        # ---- Placement de la légende à l’intérieur ----
        fig_noise_and_offset[f].update_layout(legend_title_text='')
        fig_noise_and_offset[f].update_layout(
            legend=dict(
                # Position (0 = bord gauche/bas, 1 = bord droit/haut)
                x=0.98,          # légèrement à l’intérieur du bord gauche
                y=0.98,          # près du bord supérieur
                xanchor='right', # ancre horizontale
                yanchor='top',  # ancre verticale
                bgcolor='rgba(255,255,255,0.8)',  # fond semi‑transparent
                bordercolor='gray',
                borderwidth=1
            )
        )

def fig_noise_and_offset_layout_vout(fig_noise_and_offset):
    fig_noise_and_offset[0].update_yaxes(title_text='ADU rms')
    fig_noise_and_offset[1].update_yaxes(title_text='ADUs')
    fig_noise_and_offset[0].update_layout(title_text='Filter output', title_x=0.5)
    fig_noise_and_offset[1].update_layout(title_text='Filter output', title_x=0.5)
    for f in range(2):
        fig_noise_and_offset[f].update_xaxes(title_text='Tube number')
        series_names = ["Channel A", "Channel B"]
        for i, name in enumerate(series_names):
            fig_noise_and_offset[f].data[i].name = name
        fig_noise_and_offset[f].update_xaxes(
            tickmode="linear",   # graduations régulières
            tick0=0,              # première graduation
            dtick=1,              # pas de 1 unité
            tickformat="d"       # affichage sans décimales
        )
        # ---- Placement de la légende à l’intérieur ----
        fig_noise_and_offset[f].update_layout(legend_title_text='')
        fig_noise_and_offset[f].update_layout(
            legend=dict(
                # Position (0 = bord gauche/bas, 1 = bord droit/haut)
                x=0.98,          # légèrement à l’intérieur du bord gauche
                y=0.98,          # près du bord supérieur
                xanchor='right', # ancre horizontale
                yanchor='top',  # ancre verticale
                bgcolor='rgba(255,255,255,0.8)',  # fond semi‑transparent
                bordercolor='gray',
                borderwidth=1
            )
        )

def reset_spectra():
    global ANALOG_MAX_LIST,ANALOG_MIN_LIST
    #ANALOG_MAX_LIST=np.empty((0,4))
    ANALOG_MAX_LIST=[]
    ANALOG_MIN_LIST=[]

def update_fig_noise_and_offset(fig_noise_vin,fig_noise_vout,fig_offset_vin,fig_offset_vout):
    match noise_or_offset_toggle.value:
        case 'RMS noise':
            FIG_NOISE_AND_OFFSET_VIN.figure=fig_noise_vin
            FIG_NOISE_AND_OFFSET_VIN.set_visibility(True)
            FIG_NOISE_AND_OFFSET_VIN.update()
            FIG_NOISE_AND_OFFSET_VOUT.figure=fig_noise_vout
            FIG_NOISE_AND_OFFSET_VOUT.set_visibility(True)
            FIG_NOISE_AND_OFFSET_VOUT.update()
        case 'Offsets':
            FIG_NOISE_AND_OFFSET_VIN.figure=fig_offset_vin
            FIG_NOISE_AND_OFFSET_VIN.set_visibility(True)
            FIG_NOISE_AND_OFFSET_VIN.update()
            FIG_NOISE_AND_OFFSET_VOUT.figure=fig_offset_vout
            FIG_NOISE_AND_OFFSET_VOUT.set_visibility(True)
            FIG_NOISE_AND_OFFSET_VOUT.update()
#TODO start tube numbering at 1

async def start_noise_measurement():
    global RMS_TABLE
    global OFFSET_TABLE
    global TRACES_COUNTER
    TRACES_COUNTER=0
    tube_RMS_mean=[]
    tube_OFFSET_mean=[]
    traces_subpath_copy=traces_subpath.value
    traces_subpath.value=noise_subpath.value
    scope_trigger_mode.value='self'
    check_data_folder(noise_path.value+'/'+noise_subpath.value )
    for tube in range(config.det.nb_of_tubes):
        tube_number.value=tube+1
        print("Tube number:", tube_number.value)
        stats_or_spectra_toggle.value='Statistics'
        if noise_meas_button._state:
            RMS_TABLE=[]
            OFFSET_TABLE=[]
            n=ui.notification("Saving oscilloscope traces for tube #" + str(tube), position='bottom-left')
            traces_autosave_checkbox.value=True
            scope_switch.value=True
            while scope_switch.value==True:
                await asyncio.sleep(1)
            n.dismiss()
            scope_switch.value=False
            tube_RMS_mean.append(np.sqrt(np.sum(np.square(np.array(RMS_TABLE)),0)/np.shape(np.array(RMS_TABLE))[0]))
            tube_OFFSET_mean.append(np.mean(np.array(OFFSET_TABLE),0))
            fig_noise_vin=px.line(np.array(tube_RMS_mean)[:,:2],title='RMS noise per tube',markers=True)
            fig_offset_vin=px.line(np.array(tube_OFFSET_mean)[:,:2],title='Offset per tube',markers=True)
            fig_noise_and_offset_layout_vin([fig_noise_vin,fig_offset_vin])
            fig_noise_vout=px.line(np.array(tube_RMS_mean)[:,2:],title='RMS noise per tube VOUT',markers=True)
            fig_offset_vout=px.line(np.array(tube_OFFSET_mean)[:,2:],title='Offset per tube',markers=True)
            fig_noise_and_offset_layout_vout([fig_noise_vout,fig_offset_vout])
            update_fig_noise_and_offset(fig_noise_vin,fig_noise_vout,fig_offset_vin,fig_offset_vout)
            await asyncio.sleep(0.1)
        else:
            pass
    traces_subpath.value=traces_subpath_copy
    traces_autosave_checkbox.value=False
    fullPath=noise_path.value+'/'+noise_subpath.value+'/'
    dataFile=fullPath+'rms_noise.txt'
    print("dataFile:", dataFile)
    np.savetxt(dataFile, tube_RMS_mean , fmt='%.2f')
    dataFile=fullPath+'offsets.txt'
    np.savetxt(dataFile, tube_OFFSET_mean , fmt='%.2f')
    dataFile=fullPath+'Vin_rms_noise.pdf'
    fig_noise_vin.write_image(dataFile)
    dataFile=fullPath+'Vin_offsets.pdf'
    fig_offset_vin.write_image(dataFile)
    dataFile=fullPath+'Vout_rms_noise.pdf'
    fig_noise_vout.write_image(dataFile)
    dataFile=fullPath+'Vout_offsets.pdf'
    fig_offset_vout.write_image(dataFile) 
    ui.update

######################################################################
# GUI functions
######################################################################

def update_GUI_scope_settings(): 

    def get_value(rows, key_search, value_search, key_return):
        """
        Retourne la valeur associée à `key_return` dans la première ligne où
        `key_search` == `value_search`. Retourne None si aucune ligne ne correspond.
        """
        for row in rows:
            if row.get(key_search) == value_search:
                #print("row.get(key_search):", row.get(key_search))
                #print("row['type']:", row['type'])
                match row['type']:
                    case 'Decimal':
                        #print("row.get(key_return):", row.get(key_return))
                        return int(row.get(key_return))
                    case 'Hexadecimal':
                        #print("int(row.get(key_return),16):", int(row.get(key_return),16))
                        return(int(row.get(key_return),16))
        return None

    if config.chatty:  
        print("Update signal processing parameters in the oscilloscope menu of the GUI using the registers values present in the register menu of the GUI")

    # Modif 10/12/2026 - JM for DT1260 compatibility 

    pfx = "REGFILE_0_" if config.hardware == "DT1260" else "PCFG_"
    
    Trigger_Thresh.value=get_value(table.rows,'name', pfx+'TRG_THRS' if config.hardware == "DT1260" else pfx+'THRS','value')
    #Trigger_Thresh.value=mV_per_ADU*get_value(table.rows,'name', 'PCFG_THRS','value')
    Trigger_Source.value=(Trigger_Source.options[(get_value(table.rows,'name', pfx+'TRG_SOURCE','value'))])
    Trigger_Mode.value=(Trigger_Mode.options[(get_value(table.rows,'name', pfx+'TRG_MODE','value'))])
    Trigger_hysteresis.value=get_value(table.rows,'name', pfx+'TRG_HIST' if config.hardware == "DT1260" else pfx+'HIST','value')
    Trigger_hold_off.value=(1E6/digitizer.ADC_sampling_freq)*get_value(table.rows,'name', pfx+'TRG_HOFF' if config.hardware == "DT1260" else pfx+'TRG_HOLD','value')
    Trigger_output_width.value=(1E6/digitizer.ADC_sampling_freq)*get_value(table.rows,'name', pfx+'TRG_OUT_W' if config.hardware == "DT1260" else pfx+'TRG_W','value')
    Gate_window.value =(1E6/digitizer.ADC_sampling_freq)*get_value(table.rows,'name', pfx+'GATE_W','value')
    polarity.value=(polarity.options[int(get_value(table.rows,'name',pfx+'POL','value'))])
    #offset.value=get_value(table.rows,'name', 'PCFG_RAWOFS','value')
    offset_key = pfx+'OFFSET' if config.hardware == "DT1260" else pfx+'RAWOFS'
    offset_val = get_value(table.rows,'name', offset_key,'value')
    offset.value=digitizer.mV_per_ADU*(offset_val if offset_val is not None else 0)
    if config.hardware == "DT1260":
        analog_offset_val = get_value(table.rows, 'name', 'ANALOG_OFFSET', 'value')
        if analog_offset_val is not None:
            # Convert 12-bit DAC registry value (0-4095) to physical mV (-1000 to +1000 mV)
            analog_offset.value = round(((analog_offset_val / 4095.0) * 2000.0) - 1000.0, 2)
    # OFFSETS MENU TO BE MODIFIED SINCE OFFSETS SEEM TOP BE PER CHANNEL IN THIS FIRMWARE
    Probe_Selection.value=(Probe_Selection.options[(get_value(table.rows,'name',pfx+'PRB_SEL','value'))])

    c11_key = pfx+'COEFF11' if config.hardware == "DT1260" else pfx+'C11'
    cpz_key = pfx+'COEFFPZ' if config.hardware == "DT1260" else pfx+'CPZ'
    c11_val = get_value(table.rows,'name', c11_key,'value')
    cpz_val = get_value(table.rows,'name', cpz_key,'value')
    c11_val = c11_val if c11_val is not None else 0
    cpz_val = cpz_val if cpz_val is not None else 1

    tau.value = (np.round((1E6*(2 * math.pi) / ((math.log(((c11_val - 0.5 )/ 16384)))/(-2.71072)*digitizer.ADC_sampling_freq)),1))
    pz.value = np.round( 1E6* (32768 / (digitizer.ADC_sampling_freq*cpz_val  )) , 1)
    
    flt_val = get_value(table.rows,'name', pfx+'FLT_CFG','value')
    if flt_val is not None:
        FLT_CFG_bits = bin(flt_val)[2:].zfill(13)
        Att1.value=int(str(FLT_CFG_bits[-4:]), 2)
        Att2.value=int(str(FLT_CFG_bits[-8:-4]), 2)
        BL_IN_Checkbox.value=bool(int(FLT_CFG_bits[-5]))
        PZ_Checkbox.value = bool(int(FLT_CFG_bits[-4]))
        Filter1_Checkbox.value= bool(int(FLT_CFG_bits[-3]))
        Filter2_Checkbox.value= bool(int(FLT_CFG_bits[-2]))
        BL_OUT_Checkbox.value= bool(int(FLT_CFG_bits[-1]))

    
    
    # Trigger_Thresh.value=get_value(table.rows,'name', 'PCFG_THRS','value')
    # #Trigger_Thresh.value=mV_per_ADU*get_value(table.rows,'name', 'PCFG_THRS','value')
    # Trigger_Source.value=(Trigger_Source.options[(get_value(table.rows,'name', 'PCFG_TRG_SOURCE','value'))])
    # Trigger_Mode.value=(Trigger_Mode.options[(get_value(table.rows,'name', 'PCFG_TRG_MODE','value'))])
    # Trigger_hysteresis.value=get_value(table.rows,'name', 'PCFG_HIST','value')
    # Trigger_hold_off.value=(1E6/digitizer.ADC_sampling_freq)*get_value(table.rows,'name', 'PCFG_TRG_HOLD','value')
    # Trigger_output_width.value=(1E6/digitizer.ADC_sampling_freq)*get_value(table.rows,'name', 'PCFG_TRG_W','value')
    # Gate_window.value =(1E6/digitizer.ADC_sampling_freq)*get_value(table.rows,'name', 'PCFG_GATE_W','value')
    # polarity.value=(polarity.options[int(get_value(table.rows,'name','PCFG_POL','value'))])
    # #offset.value=get_value(table.rows,'name', 'PCFG_RAWOFS','value')
    # offset.value=digitizer.mV_per_ADU*get_value(table.rows,'name', 'PCFG_RAWOFS','value')
    # # OFFSETS MENU TO BE MODIFIED SINCE OFFSETS SEEM TOP BE PER CHANNEL IN THIS FIRMWARE
    # Probe_Selection.value=(Probe_Selection.options[(get_value(table.rows,'name','PCFG_PRB_SEL','value'))])

    # tau.value = (np.round((1E6*(2 * math.pi) / ((math.log((((get_value(table.rows,'name', 'PCFG_C11','value')) - 0.5 )/ 16384)))/(-2.71072)*digitizer.ADC_sampling_freq)),1))
    # pz.value = np.round( 1E6* (32768 / (digitizer.ADC_sampling_freq*(get_value(table.rows,'name', 'PCFG_CPZ','value'))  )) , 1)
    # FLT_CFG_bits=bin((get_value(table.rows,'name', 'PCFG_FLT_CFG','value')))[2:]
    # Att1.value=int(str(FLT_CFG_bits[9:13]), 2)
    # Att2.value=int(str(FLT_CFG_bits[5:9]), 2)
    # BL_IN_Checkbox.value=bool(FLT_CFG_bits[4])
    # PZ_Checkbox.value = bool(FLT_CFG_bits[3])
    # Filter1_Checkbox.value= bool(FLT_CFG_bits[2])
    # Filter2_Checkbox.value= bool(FLT_CFG_bits[1])
    # BL_OUT_Checkbox.value= bool(FLT_CFG_bits[0])



    ui.update
    print("exit update_GUI_scope_settings function")
    return

def registers_table_update():

    def set_value(rows, key_search, value_search, key_to_modify, new_value):
        """
        Retourne la valeur associée à `key_return` dans la première ligne où
        `key_search` == `value_search`. Retourne None si aucune ligne ne correspond.
        """
        for row in rows:
            if row.get(key_search) == value_search:
                match row['type']:
                    case 'Decimal':
                        row[key_to_modify]= int(new_value)
                    case 'Hexadecimal':
                        row[key_to_modify]= hex(new_value)
        return None

    # Modif 10/12/2026 - JM for DT1260 compatibility 
    pfx = "REGFILE_0_" if config.hardware == "DT1260" else "PCFG_"
    
    set_value(table.rows,'name', pfx+'TRG_THRS' if config.hardware == "DT1260" else pfx+'THRS','value',(Trigger_Thresh.value))
    #set_value(table.rows,'name', 'PCFG_THRS','value',round(Trigger_Thresh.value/mV_per_ADU))
    set_value(table.rows,'name',  pfx+'TRG_SOURCE','value',(Trigger_Source.options.index(Trigger_Source.value)))
    set_value(table.rows,'name',  pfx+'TRG_MODE','value',(Trigger_Mode.options.index(Trigger_Mode.value)))
    set_value(table.rows,'name', pfx+'TRG_HIST' if config.hardware == "DT1260" else pfx+'HIST','value',(Trigger_hysteresis.value))
    set_value(table.rows,'name', pfx+'TRG_HOFF' if config.hardware == "DT1260" else pfx+'TRG_HOLD','value',round((Trigger_hold_off.value)/(1E6/digitizer.ADC_sampling_freq)))
    set_value(table.rows,'name', pfx+'TRG_OUT_W' if config.hardware == "DT1260" else pfx+'TRG_W','value',round(Trigger_output_width.value/(1E6/digitizer.ADC_sampling_freq)))
    set_value(table.rows,'name', pfx+'GATE_W','value',round(Gate_window.value/(1E6/digitizer.ADC_sampling_freq)))
    set_value(table.rows,'name', pfx+'POL','value',(polarity.options.index(polarity.value)))
    
    #set_value(table.rows,'name', 'PCFG_RAWOFS','value',(offset.value))
    offset_key = pfx+'OFFSET' if config.hardware == "DT1260" else pfx+'RAWOFS'
    safe_offset = offset.value if offset.value is not None else 0
    set_value(table.rows,'name', offset_key,'value',round(safe_offset/digitizer.mV_per_ADU))
    if config.hardware == "DT1260":
        safe_analog_offset = analog_offset.value if analog_offset.value is not None else 0.0
        # Enforce physical hardware boundaries for DT1260 (2Vpp dynamic range)
        safe_analog_offset = max(-1000.0, min(1000.0, safe_analog_offset))
        
        # Map physical mV (-1000 to +1000) to 12-bit DAC registry value (0-4095)
        dac_value = int(round(((safe_analog_offset + 1000.0) / 2000.0) * 4095.0))
        set_value(table.rows, 'name', 'ANALOG_OFFSET', 'value', dac_value)
        
    set_value(table.rows,'name', pfx+'PRB_SEL','value',(Probe_Selection.options.index(Probe_Selection.value)))
    
    TS = (2 * math.pi) / (tau.value*1E-6*digitizer.ADC_sampling_freq)
    pzcoeff2_d =int (32768 / (digitizer.ADC_sampling_freq*pz.value*1E-6))
    coeff11_d = int(math.exp(-2.71072*TS) * 16384 + 0.5)
    coeff12_d = int(2 * math.exp(-1.35536*TS)*math.cos(0.327948*TS) * 16384 + 0.5)
    coeff21_d = int(math.exp(-2.36216*TS) * 16384 + 0.5)
    coeff22_d = int(2 * math.exp(-1.18108*TS)* math.cos(1.06037*TS) * 16384 + 0.5)

    pzcoeff2_h= hex(int(pzcoeff2_d)) 
    coeff11_h=hex(int(coeff11_d))
    coeff12_h=hex(int(coeff12_d))
    coeff21_h=hex(int(coeff21_d))
    coeff22_h=hex(int(coeff22_d))

    c11_key = pfx+'COEFF11' if config.hardware == "DT1260" else pfx+'C11'
    c12_key = pfx+'COEFF12' if config.hardware == "DT1260" else pfx+'C12'
    c21_key = pfx+'COEFF21' if config.hardware == "DT1260" else pfx+'C21'
    c22_key = pfx+'COEFF22' if config.hardware == "DT1260" else pfx+'C22'
    cpz_key = pfx+'COEFFPZ' if config.hardware == "DT1260" else pfx+'CPZ'

    set_value(table.rows,'name', cpz_key,'value',pzcoeff2_d)
    set_value(table.rows,'name', c11_key,'value',coeff11_d)
    set_value(table.rows,'name', c12_key,'value',coeff12_d)
    set_value(table.rows,'name', c21_key,'value',coeff21_d)
    set_value(table.rows,'name', c22_key,'value',coeff22_d)
    
    # set_value(table.rows,'name', 'PCFG_CPZ','value',pzcoeff2_h)
    # set_value(table.rows,'name', 'PCFG_C11','value',coeff11_h)
    # set_value(table.rows,'name', 'PCFG_C12','value',coeff12_h)
    # set_value(table.rows,'name', 'PCFG_C21','value',coeff21_h)
    # set_value(table.rows,'name', 'PCFG_C22','value',coeff22_h)
    
    # FLT_CFG register value for the configuration of the filter stage
    Att1_bits=np.binary_repr(int(Att1.value), width=4)
    Att2_bits=np.binary_repr(int(Att2.value), width=4)
    BL_in_bit=np.binary_repr(BL_IN_Checkbox.value, width=1)
    PZ_bit=np.binary_repr(PZ_Checkbox.value, width=1)
    G1_bit=np.binary_repr(Filter1_Checkbox.value, width=1)
    G2_bit=np.binary_repr(Filter2_Checkbox.value, width=1)
    BL_out_bit=np.binary_repr(BL_OUT_Checkbox.value, width=1)

    FLT_CFG_bits='000'+BL_out_bit+G1_bit+G2_bit+PZ_bit+BL_in_bit+Att2_bits+Att1_bits

    def bin_to_hex(binary_str):
        return hex(int(binary_str, 2))[2:] 

    set_value(table.rows,'name', pfx+'FLT_CFG','value',int(bin_to_hex(FLT_CFG_bits),16))

    # set_value(table.rows,'name', 'PCFG_THRS','value',(Trigger_Thresh.value))
    # #set_value(table.rows,'name', 'PCFG_THRS','value',round(Trigger_Thresh.value/mV_per_ADU))
    # set_value(table.rows,'name',  'PCFG_TRG_SOURCE','value',(Trigger_Source.options.index(Trigger_Source.value)))
    # set_value(table.rows,'name',  'PCFG_TRG_MODE','value',(Trigger_Mode.options.index(Trigger_Mode.value)))
    # set_value(table.rows,'name', 'PCFG_HIST','value',(Trigger_hysteresis.value))
    # set_value(table.rows,'name', 'PCFG_TRG_HOLD','value',round((Trigger_hold_off.value)/(1E6/digitizer.ADC_sampling_freq)))
    # set_value(table.rows,'name', 'PCFG_TRG_W','value',round(Trigger_output_width.value/(1E6/digitizer.ADC_sampling_freq)))
    # set_value(table.rows,'name', 'PCFG_GATE_W','value',round(Gate_window.value/(1E6/digitizer.ADC_sampling_freq)))
    # set_value(table.rows,'name', 'PCFG_POL','value',(polarity.options.index(polarity.value)))
    # #set_value(table.rows,'name', 'PCFG_RAWOFS','value',(offset.value))
    # set_value(table.rows,'name', 'PCFG_RAWOFS','value',round((offset.value)/digitizer.mV_per_ADU))
    # set_value(table.rows,'name', 'PCFG_PRB_SEL','value',(Probe_Selection.options.index(Probe_Selection.value)))
    
    # TS = (2 * math.pi) / (tau.value*1E-6*digitizer.ADC_sampling_freq)
    # pzcoeff2_d =int (32768 / (digitizer.ADC_sampling_freq*pz.value*1E-6))
    # coeff11_d = int(math.exp(-2.71072*TS) * 16384 + 0.5)
    # coeff12_d = int(2 * math.exp(-1.35536*TS)*math.cos(0.327948*TS) * 16384 + 0.5)
    # coeff21_d = int(math.exp(-2.36216*TS) * 16384 + 0.5)
    # coeff22_d = int(2 * math.exp(-1.18108*TS)* math.cos(1.06037*TS) * 16384 + 0.5)

    # pzcoeff2_h= hex(int(pzcoeff2_d)) 
    # coeff11_h=hex(int(coeff11_d))
    # coeff12_h=hex(int(coeff12_d))
    # coeff21_h=hex(int(coeff21_d))
    # coeff22_h=hex(int(coeff22_d))

    # set_value(table.rows,'name', 'PCFG_CPZ','value',pzcoeff2_d)
    # set_value(table.rows,'name', 'PCFG_C11','value',coeff11_d)
    # set_value(table.rows,'name', 'PCFG_C12','value',coeff12_d)
    # set_value(table.rows,'name', 'PCFG_C21','value',coeff21_d)
    # set_value(table.rows,'name', 'PCFG_C22','value',coeff22_d)

    # # set_value(table.rows,'name', 'PCFG_CPZ','value',pzcoeff2_h)
    # # set_value(table.rows,'name', 'PCFG_C11','value',coeff11_h)
    # # set_value(table.rows,'name', 'PCFG_C12','value',coeff12_h)
    # # set_value(table.rows,'name', 'PCFG_C21','value',coeff21_h)
    # # set_value(table.rows,'name', 'PCFG_C22','value',coeff22_h)
    
    # # FLT_CFG register value for the configuration of the filter stage
    # Att1_bits=np.binary_repr(int(Att1.value), width=4)
    # Att2_bits=np.binary_repr(int(Att2.value), width=4)
    # BL_in_bit=np.binary_repr(BL_IN_Checkbox.value, width=1)
    # PZ_bit=np.binary_repr(PZ_Checkbox.value, width=1)
    # G1_bit=np.binary_repr(Filter1_Checkbox.value, width=1)
    # G2_bit=np.binary_repr(Filter2_Checkbox.value, width=1)
    # BL_out_bit=np.binary_repr(BL_OUT_Checkbox.value, width=1)

    # FLT_CFG_bits='000'+BL_out_bit+G1_bit+G2_bit+PZ_bit+BL_in_bit+Att2_bits+Att1_bits

    # def bin_to_hex(binary_str):
    #     return hex(int(binary_str, 2))[2:] 

    # set_value(table.rows,'name', 'PCFG_FLT_CFG','value',int(bin_to_hex(FLT_CFG_bits),16))

    ui.update(table)
    ui.update()

async def close_program():

    print("Stopping acquisition")
    live_mode_switch.value=False
    await startToggleButton.toggle()

    print("Disconnecting SciSDK")
    digitizer.disconnect()

    # Give time for SSH command to be transmitted
    print("Waiting before closing GUI")
    await asyncio.sleep(1)

    print("Closing browser window")
    await ui.run_javascript('window.close()')

    await asyncio.sleep(0.5)

    print("Stopping NiceGUI server")
    app.shutdown()

######################################################################
# Custom GUI buttons
######################################################################

class noise_ToggleButton(ui.button):
    def __init__(self, *args, **kwargs) -> None:
        
        self._state = False
        super().__init__(*args, **kwargs)
        self.on('click', self.toggle)

    async def toggle(self) -> None:
        """Toggle the button state."""
        if not self._state:
            self._state = not self._state
            self.update()
            await asyncio.sleep(1)
            await start_noise_measurement()
            if self._state:
                self._state = not self._state
                self.set_visibility(1)
            self.update()
            self.enable
        else :
            #self.set_visibility(0)
            self._state = not self._state
            self.update()
            self.disable
            await asyncio.sleep(1)
            #self.set_visibility(1)
            self.enable
            #self.update()  
        #time.sleep(2)

    def update(self) -> None:
        self.props(f'color={"red" if self._state else "blue"}')
        self.props(f'icon={"block" if self._state else "ads_click"}')
        if self._state : 
            self.text="Stop"
        else :
            self.text="Start"
        super().update()

class acqToggleButton(ui.button):
    def __init__(self, *args, **kwargs) -> None:
        
        self._state = False
        super().__init__(*args, **kwargs)
        self.on('click', self.toggle)

    async def toggle(self) -> None:
        """Toggle the button state."""
        if not self._state:
            self._state = not self._state
            self.update()
            #await asyncio.sleep(1)
            await start_acquisition()
            if self._state:
                self._state = not self._state
                self.set_visibility(1)
            self.update()
            self.enable
        else :
            #self.set_visibility(0)
            self._state = not self._state
            self.update()
            self.disable
            await asyncio.sleep(1)
            #self.set_visibility(1)
            self.enable
            #self.update()  
        #time.sleep(2)

    def update(self) -> None:
        self.props(f'color={"red" if self._state else "blue"}')
        self.props(f'icon={"block" if self._state else "ads_click"}')
        if self._state : 
            self.text="Stop"
        else :
            self.text="Start"
        super().update()

####################################################################################
# GUI layout
####################################################################################

# GUI browser tab title
if config.debug_mode:
    ui.page_title('QDIV-gui - Test Mode')
else:
    ui.page_title('QDIV-gui')

# GUI top menu
with ui.row().classes('w-full no-wrap'):
    with ui.row().classes('w-full'):
        
        # GUI title
        with html.section().style('font-size: 250%').classes('no-wrap'):
            html.strong('QDIV-gui ').classes('w-1/8') \
                .classes('cursor-pointer') \
                .tooltip('Python Graphical User Interface (version ' + version +  ') for Position-Sensitive Neutron Detectors read-out by the resistive-charge-division method implemented in the QDIV firmware initially developped at the ILL and running in CAEN digitizers.')
            html.hr()

        with ui.row().classes('gap-6 no wrap '):
            logo_1=ui.image('logos/ILL_logo.png').classes('w-14 h-auto  object-contain top-3')
            logo_2=ui.image('logos/ESS_logo.png').classes('w-20 h-auto  object-contain top-3')
            logo_3=ui.image('logos/ISIS_logo.png').classes('w-20 h-auto  object-contain top-3')
            logo_4=ui.image('logos/FRMII_logo.png').classes('w-20 h-auto  object-contain top-3')

        

# GUI tab selection
    with ui.row().classes('justify-end'):
        async def on_tab_change(event):
            if DIGITIZER_RECONNECT_IN_PROGRESS and event.value != 'd':
                tabs.value = 'd'
                return

            if event.previous_value == 'a' and event.value != 'a':
                live_mode_switch.value = False
                if startToggleButton._state:
                    await startToggleButton.toggle()

            if event.previous_value == 'o' and event.value != 'o' and SCOPE_NOTIFICATION is not None:
                SCOPE_NOTIFICATION.dismiss()

            if event.value == 'o':
                reset_scope_noise_spectra()
                scope_switch.value = True
                line_updates.activate()
            else:
                scope_switch.value = False
                line_updates.deactivate()

        with ui.tabs() as tabs:
            ui.tab('a', label='Acquisition', icon='image')
            #ui.tab('s', label='Spectrum', icon='filter')
            ui.tab('o', label='Oscilloscope', icon='filter')
            ui.tab('n', label='Elec. noise', icon='waves').classes("justify-end")
            ui.tab('g', label='Gain uniformity', icon='equalizer').classes("justify-end")
            ui.tab('d', label='Settings', icon='settings')
            ui.tab('X', label='Close', icon='close').classes("justify-end")

# GUI tab panels
with ui.tab_panels(
    tabs, value='d' if DIGITIZER_CONNECTION_ERROR else 'a'
).classes('w-full'):
    # GUI tab "Acquisition"
    with ui.tab_panel('a'):
        with ui.row().style(
            'width: 100%; max-width: 100%; min-width: 0; flex-wrap: nowrap; overflow-x: hidden;'
        ):
            with ui.column().classes('w-1/5 min-w-0'):
                # Acquisition parameters
                live_mode_switch = ui.switch('LIVE MODE',on_change=live_mode)
                acq_Trigger_Thresh=ui.number(label='Filter threshold [0-'+str(2**digitizer.filter_output_bit_depth)+']', value=0, format='%d').classes('w-full no-wrap')
                startToggleButton=acqToggleButton(text='Start').classes('w-full')
                expT=ui.number(label='Acquisition time (s)', value=1.0, format='%.2f',).classes('w-full no-wrap')
                repetitions=ui.number(label='Number of acquisitions', value=1, format='%d').classes('w-full no-wrap')
                
                # File saving parameters
                def plots_saving_click(): 
                    match plots_saving_checkbox.value:
                        case 0:
                            path.visible=False
                            subpath.visible=False
                            list_saving_checkbox.visible=False
                        case 1: 
                            path.visible=True
                            subpath.visible=True
                            list_saving_checkbox.visible=True
                    ui.update
                    return
                
                plots_saving_checkbox = ui.checkbox('Save plots',value=False,on_change=plots_saving_click)
                list_saving_checkbox = ui.checkbox('Save LIST data',value=False).bind_visibility_from(plots_saving_checkbox,'value').classes('w-full')
                subpath=ui.input(label='Subpath',value=config.det.name + '_' +str(config.det.SN).zfill(2)  +'/' + str(date.today())+'/run1',
                validation={'Input too long': lambda value: len(value) < 50}).bind_visibility_from(plots_saving_checkbox,'value').classes('w-full')
                path=ui.input(label='Path',value=config.path,
                validation={'Input too long': lambda value: len(value) < 50}).bind_visibility_from(plots_saving_checkbox,'value').classes('w-full')
        
            with ui.column().style(
                'flex: 1 1 0%; min-width: 0; max-width: 100%; overflow-x: hidden;'
            ).classes('justify-center no-wrap items-center'):
                
                with ui.row().style(
                    'width: 100%; max-width: 100%; min-width: 0; flex-wrap: nowrap; align-items: center; gap: 0.75rem;'
                ):
                    acq_fig_selec_toggle = ui.toggle(
                        ['Image','Pulse Height Spectra','Single tube','Pulse height vs position'],
                        value='Image',
                        on_change=update_acquisition_figures,
                    ).classes('justify-center no-wrap')
                    with ui.row().style(
                        'margin-left: auto; flex-wrap: nowrap; align-items: center; gap: 0.65rem;'
                    ):
                        with ui.row().style(
                            'min-height: 3.25rem; align-items: center; gap: 0.55rem; padding: 0.55rem 0.9rem; border: 1px solid #dbe2ea; border-radius: 0.5rem; background: #f8fafc;'
                        ):
                            ui.label('Rate').style(
                                'font-size: 0.8rem; color: #64748b; font-weight: 600;'
                            )
                            acq_counts_per_second_label = ui.label(
                                '0.00 counts/s'
                            ).style('font-size: 1.05rem; font-weight: 600;')
                        with ui.row().style(
                            'min-height: 3.25rem; align-items: center; gap: 0.55rem; padding: 0.55rem 0.9rem; border: 1px solid #dbe2ea; border-radius: 0.5rem; background: #f8fafc;'
                        ):
                            ui.label('Total').style(
                                'font-size: 0.8rem; color: #64748b; font-weight: 600;'
                            )
                            acq_total_counts_label = ui.label(
                                '0 counts'
                            ).style('font-size: 1.05rem; font-weight: 600;')
                with ui.row().classes('w-full justify-end no-wrap items-center'): 
                    tube_number=ui.number(label='Tube number', min=1,max=config.det.nb_of_tubes,value=1, format='%d',on_change=update_acquisition_figures).classes('w-1/8 mx-auto justify-center no-wrap').bind_visibility_from(acq_fig_selec_toggle, 'value', lambda v: 'Single tube' in v)
                fig=px.imshow(
                    np.ones([config.det.nb_of_tubes, config.nb_of_pixels_per_tube]),
                    x=np.arange(config.nb_of_pixels_per_tube),
                    y=np.arange(1, config.det.nb_of_tubes + 1),
                    aspect=config.det.aspect_ratio,
                    labels=dict(x="X channel", y="Y channel", color="Counts"),
                )
                
                with ui.column().classes('w-full justify-center no-wrap items-center'):

                    with ui.row().style(
                        'width: 100%; max-width: 100%; min-width: 0; flex-wrap: nowrap; align-items: flex-start;'
                    ):
                        with ui.column().style(
                            'width: 100%; max-width: 100%; min-width: 0;'
                        ) as acquisition_2d_view:
                            def update_acquisition_intensity_min(event):
                                if event.value >= acq_intensity_max.value:
                                    acq_intensity_max.value = event.value + 1
                                acq_intensity_min_value_label.text = f'{acq_intensity_min.value}%'
                                acq_intensity_max_value_label.text = f'{acq_intensity_max.value}%'
                                update_acquisition_figures()

                            def update_acquisition_intensity_max(event):
                                if event.value <= acq_intensity_min.value:
                                    acq_intensity_min.value = event.value - 1
                                acq_intensity_min_value_label.text = f'{acq_intensity_min.value}%'
                                acq_intensity_max_value_label.text = f'{acq_intensity_max.value}%'
                                update_acquisition_figures()

                            def auto_adjust_acquisition_intensity():
                                acq_intensity_min.value = 0
                                acq_intensity_max.value = 100
                                acq_intensity_min_value_label.text = '0%'
                                acq_intensity_max_value_label.text = '100%'
                                update_acquisition_figures()

                            def toggle_acquisition_phs_lines():
                                show_lines = not acq_phs_lines_plot.visible
                                acq_phs_lines_plot.set_visibility(show_lines)
                                acq_phs_lines_button.text = (
                                    'Hide all spectra' if show_lines else 'Plot all spectra'
                                )
                                if show_lines:
                                    update_acquisition_figures()

                            def toggle_acquisition_phs_mean_plot():
                                show_plot = not acq_phs_mean_plot.visible
                                acq_phs_mean_plot.set_visibility(show_plot)
                                acq_phs_mean_options_row.set_visibility(show_plot)
                                acq_phs_mean_button.text = (
                                    'Hide mean pulse height plot'
                                    if show_plot else 'Mean pulse height per tube'
                                )
                                update_acquisition_figures()

                            with ui.row().style(
                                'width: 100%; max-width: 100%; min-width: 0; flex-wrap: nowrap; align-items: center;'
                            ):
                                with ui.column().style(
                                    'width: 0; min-width: 0; flex: 1 1 0%;'
                                ):
                                    ACQ_FIG1 = ui.plotly(fig).style('width: 100%; min-width: 0;')
                                with ui.column().style(
                                    'width: 8rem; min-width: 8rem; flex: 0 0 8rem; align-items: center;'
                                ):
                                    with ui.row().style(
                                        'width: 100%; flex-wrap: nowrap; align-items: center; justify-content: center;'
                                    ):
                                        with ui.column().style('width: 50%; min-width: 0; align-items: center;'):
                                            ui.label('Min %').classes('text-caption')
                                            acq_intensity_min_value_label = ui.label('0%').classes('text-caption')
                                            acq_intensity_min = ui.slider(
                                                min=0,
                                                max=99,
                                                value=0,
                                                step=1,
                                                on_change=update_acquisition_intensity_min,
                                            ).props('vertical reverse').style(
                                                'height: 12rem; width: 1.5rem;'
                                            )
                                        with ui.column().style('width: 50%; min-width: 0; align-items: center;'):
                                            ui.label('Max %').classes('text-caption')
                                            acq_intensity_max_value_label = ui.label('100%').classes('text-caption')
                                            acq_intensity_max = ui.slider(
                                                min=1,
                                                max=100,
                                                value=100,
                                                step=1,
                                                on_change=update_acquisition_intensity_max,
                                            ).props('vertical reverse').style(
                                                'height: 12rem; width: 1.5rem;'
                                            )
                                    ui.button(
                                        'Auto adjust',
                                        on_click=auto_adjust_acquisition_intensity,
                                    ).props('dense outline').style('width: 100%;')
                            open_acquisition_2d_axis_dialog = create_plot_axis_dialog(
                                ACQ_FIG1, '2D plot axis limits'
                            )
                            with ui.row().style(
                                'width: 100%; min-width: 0; flex-wrap: wrap; justify-content: center; align-items: center; gap: 0.5rem;'
                            ):
                                acq_phs_lines_button = ui.button(
                                    'Plot all spectra',
                                    on_click=toggle_acquisition_phs_lines,
                                ).props('dense outline').bind_visibility_from(
                                    acq_fig_selec_toggle,
                                    'value',
                                    lambda value: value == 'Pulse Height Spectra',
                                )
                                acq_phs_mean_button = ui.button(
                                    'Mean pulse height per tube',
                                    on_click=toggle_acquisition_phs_mean_plot,
                                ).props('dense outline').bind_visibility_from(
                                    acq_fig_selec_toggle,
                                    'value',
                                    lambda value: value == 'Pulse Height Spectra',
                                )
                                log_checkbox = ui.checkbox(
                                    'Log intensity',
                                    value=False,
                                    on_change=update_acquisition_figures,
                                )
                                acq_x_projection_checkbox = ui.checkbox('X projection', value=False)
                                acq_y_projection_checkbox = ui.checkbox('Y projection', value=False)
                                ui.button(
                                    'Axis limits',
                                    icon='tune',
                                    on_click=open_acquisition_2d_axis_dialog,
                                ).props('dense outline')
                            acq_phs_lines_plot = ui.plotly(create_scope_line_figure(
                                range(config.nb_of_bins_in_spectrum),
                                [
                                    np.zeros(config.nb_of_bins_in_spectrum)
                                    for _ in range(config.det.nb_of_tubes)
                                ],
                                [
                                    f'Tube {tube_index + 1}'
                                    for tube_index in range(config.det.nb_of_tubes)
                                ],
                                'All tube pulse height spectra',
                                'Bins',
                                'Counts',
                            )).classes('w-full min-w-0').style('height: 28rem;')
                            acq_phs_lines_plot.set_visibility(False)
                            acq_phs_mean_plot = ui.plotly(
                                create_acquisition_phs_mean_plot(PHS)
                            ).classes('w-full min-w-0').style('height: 28rem;')
                            acq_phs_mean_plot.set_visibility(False)
                            with ui.row().style(
                                'width: 100%; flex-wrap: nowrap; justify-content: center; align-items: center; gap: 0.75rem;'
                            ) as acq_phs_mean_options_row:
                                acq_phs_mean_deviation_checkbox = ui.checkbox(
                                    'Percentage deviation',
                                    value=False,
                                    on_change=update_acquisition_figures,
                                )
                                acq_phs_deviation_box = ui.row().style(
                                    'min-height: 3.25rem; align-items: center; gap: 0.55rem; padding: 0.55rem 0.9rem; border: 1px solid #dbe2ea; border-radius: 0.5rem; background: #f8fafc;'
                                )
                                with acq_phs_deviation_box:
                                    ui.label('Min / max deviation').style(
                                        'font-size: 0.8rem; color: #64748b; font-weight: 600;'
                                    )
                                    acq_phs_deviation_range_label = ui.label(
                                        '-- / --'
                                    ).style('font-size: 1.05rem; font-weight: 600;')
                                acq_phs_deviation_box.set_visibility(False)
                            acq_phs_mean_options_row.set_visibility(False)
                            with ui.row().classes('w-full no-wrap justify-center items-center'):
                                ACQ_X_PROJECTION_PLOT = ui.plotly(create_scope_line_figure(
                                    range(config.nb_of_pixels_per_tube),
                                    [np.zeros(config.nb_of_pixels_per_tube)],
                                    ['Projection'],
                                    'X projection',
                                    'X',
                                    'Summed intensity',
                                )).bind_visibility_from(
                                    acq_x_projection_checkbox, 'value'
                                ).classes('w-1/2 min-w-0')
                                ACQ_Y_PROJECTION_PLOT = ui.plotly(create_scope_line_figure(
                                    range(1, config.det.nb_of_tubes + 1),
                                    [np.zeros(config.det.nb_of_tubes)],
                                    ['Projection'],
                                    'Y projection',
                                    'Tube number',
                                    'Summed intensity',
                                )).bind_visibility_from(
                                    acq_y_projection_checkbox, 'value'
                                ).classes('w-1/2 min-w-0')
                                ACQ_X_PROJECTION_PLOT.figure.update_layout(showlegend=False)
                                ACQ_Y_PROJECTION_PLOT.figure.update_layout(showlegend=False)
                                update_acquisition_projection_plots(
                                    np.ones((config.det.nb_of_tubes, config.nb_of_pixels_per_tube)),
                                    'Tube length (a.u.)',
                                )

                        with ui.column().classes('flex-1 min-w-0 no-wrap items-start justify-start').bind_visibility_from(
                            acq_fig_selec_toggle, 'value', lambda v: 'Single tube' in v
                        ):
                            ACQ_FIG2 = ui.plotly(create_scope_line_figure(
                                range(config.nb_of_pixels_per_tube),
                                [np.zeros(config.nb_of_pixels_per_tube)],
                                ['Counts'],
                                'Counts',
                                'Tube length (a.u.)',
                                'Counts',
                            )).classes('w-full min-w-0')
                            ACQ_FIG2.figure.update_layout(dragmode='select')
                            ACQ_FIG2.update()
                            ACQ_FIG2.on(
                                'plotly_selected',
                                handle_single_tube_gaussian_roi_selection,
                            )
                            open_acq_position_axis_dialog = create_plot_axis_dialog(
                                ACQ_FIG2, 'Single tube position axis limits'
                            )
                            with ui.row().classes('w-full no-wrap justify-center items-center'):
                                ui.switch(
                                    'Log Y',
                                    value=False,
                                    on_change=lambda event: set_plot_y_scale(
                                        ACQ_FIG2, event.value
                                    ),
                                )
                                ui.button(
                                    'Axis limits',
                                    icon='tune',
                                    on_click=open_acq_position_axis_dialog,
                                ).props('dense outline')
                            with ui.row().classes('w-full no-wrap justify-center items-center'):
                                ui.button(
                                    'Fit Gaussian',
                                    on_click=fit_single_tube_gaussian,
                                ).props('dense outline').classes('w-1/4')
                                gaussian_center_pixels = ui.number(
                                    label='Centre [px]',
                                    value=None,
                                    format='%.2f',
                                ).props('readonly dense').classes('w-1/3')
                                gaussian_fwhm_pixels = ui.number(
                                    label='FWHM [px]',
                                    value=None,
                                    format='%.2f',
                                ).props('readonly dense').classes('w-1/3')
                            with ui.row().classes('w-full no-wrap justify-center items-center'):
                                pixels_per_mm_input = ui.number(
                                    label='Pixels per mm',
                                    value=None,
                                    min=0,
                                    step=0.1,
                                    format='%.3f',
                                    on_change=update_single_tube_gaussian_units,
                                ).classes('w-1/3')
                                gaussian_center_mm = ui.number(
                                    label='Centre [mm]',
                                    value=None,
                                    format='%.3f',
                                ).props('readonly dense').classes('w-1/3')
                                gaussian_fwhm_mm = ui.number(
                                    label='FWHM [mm]',
                                    value=None,
                                    format='%.3f',
                                ).props('readonly dense').classes('w-1/3')
                            with ui.row().classes('w-full no-wrap justify-between items-center'):
                                gaussian_roi_label = ui.label(
                                    'Drag on the plot to choose a fit ROI; otherwise all pixels are used.'
                                ).classes('text-caption')
                                ui.button(
                                    'Clear ROI',
                                    on_click=clear_single_tube_gaussian_roi,
                                ).props('flat dense')
                        
                        with ui.column().classes('flex-1 min-w-0 no-wrap items-start justify-start').bind_visibility_from(
                            acq_fig_selec_toggle, 'value', lambda v: 'Single tube' in v
                        ):
                            ACQ_FIG3 = ui.plotly(create_scope_line_figure(
                                range(config.nb_of_bins_in_spectrum),
                                [
                                    np.zeros(config.nb_of_bins_in_spectrum),
                                    np.zeros(config.nb_of_bins_in_spectrum),
                                    np.zeros(config.nb_of_bins_in_spectrum),
                                ],
                                ['Ch A + Ch B', 'Ch A', 'Ch B'],
                                'Pulse Height Spectra',
                                'Bins',
                                'Counts',
                            )).classes('w-full min-w-0')
                            open_acq_spectrum_axis_dialog = create_plot_axis_dialog(
                                ACQ_FIG3, 'Single tube pulse height axis limits'
                            )
                            with ui.row().classes('w-full no-wrap justify-center'):
                                acq_single_tube_ch_a = ui.checkbox(
                                    'Ch A',
                                    value=False,
                                    on_change=lambda: set_single_tube_spectrum_channels(
                                        ACQ_FIG3,
                                        (
                                            acq_single_tube_ch_ab.value,
                                            acq_single_tube_ch_a.value,
                                            acq_single_tube_ch_b.value,
                                        ),
                                    ),
                                )
                                acq_single_tube_ch_b = ui.checkbox(
                                    'Ch B',
                                    value=False,
                                    on_change=lambda: set_single_tube_spectrum_channels(
                                        ACQ_FIG3,
                                        (
                                            acq_single_tube_ch_ab.value,
                                            acq_single_tube_ch_a.value,
                                            acq_single_tube_ch_b.value,
                                        ),
                                    ),
                                )
                                acq_single_tube_ch_ab = ui.checkbox(
                                    'Ch A + Ch B',
                                    value=True,
                                    on_change=lambda: set_single_tube_spectrum_channels(
                                        ACQ_FIG3,
                                        (
                                            acq_single_tube_ch_ab.value,
                                            acq_single_tube_ch_a.value,
                                            acq_single_tube_ch_b.value,
                                        ),
                                    ),
                                )
                                ui.switch(
                                    'Log Y',
                                    value=False,
                                    on_change=lambda event: set_plot_y_scale(
                                        ACQ_FIG3, event.value
                                    ),
                                )
                                ui.button(
                                    'Axis limits',
                                    icon='tune',
                                    on_click=open_acq_spectrum_axis_dialog,
                                ).props('dense outline')
                            set_single_tube_spectrum_channels(
                                ACQ_FIG3,
                                (
                                    acq_single_tube_ch_ab.value,
                                    acq_single_tube_ch_a.value,
                                    acq_single_tube_ch_b.value,
                                ),
                            )

    # GUI tab "Oscilloscope"
    with ui.tab_panel('o'):
        with ui.row().classes('w-full no-wrap'):
            with ui.column().classes('w-1/8 items-center '):

                html.b('Input stage')
                polarity = ui.select(label='Polarity',options=["Positive","Negative"], value="Negative").classes('w-full')
                #offset=ui.number(label='Offset [0-65535]', value=20000, format='%d').classes('w-full')
                offset=ui.number(label='Offset [mV]', value=0, format='%.2f').classes('w-full')
                if config.hardware == "DT1260":
                    analog_offset=ui.number(label='Analog Offset [mV]', value=0, min=-1000, max=1000, format='%.2f').classes('w-full')
                html.b('Digital Filter')
                Trigger_Thresh=ui.number(label='Filter threshold [0-'+str(2**digitizer.filter_output_bit_depth)+']', value=0, format='%d').classes('w-full')
                #Trigger_Thresh=ui.number(label='Filter threshold [mV]', value=0, format='%d').classes('w-full')
                Trigger_Thresh.bind_value(acq_Trigger_Thresh)

                Trigger_Source = ui.select(label='Source',options=["Filter output","Filter input"], value="Filter output").classes('w-full')
                Trigger_Mode = ui.select(label='Mode',options=["A+B","No internal trigger","A or B","A & B"], value="A+B").classes('w-full')
                Trigger_hysteresis = ui.number(label='Hysteresis [0-65535]', value=1000, format='%d').classes('w-full') 
                Trigger_hold_off = ui.number(label='Hold-off time (us)', value=1, format='%.2f').classes('w-full')
                Trigger_output_width = ui.number(label='Trigger output width (us)', value=0.1, format='%.2f').classes('w-full')
                Gate_window = ui.number(label='Gate window (us)', value=1, format='%.2f').classes('w-full')


            with ui.column().classes('w-1/8 items-center '):
                #html.b('Digital filter')
                registers_table_update_button=ui.button(text='Apply filter settings',on_click=lambda:(registers_table_update(),digitizer.set_registers(table))).classes('w-full')
                tau=ui.number(label='Shaping time (us)', value=1.0, format='%.1f').classes('w-full')
                pz=ui.number(label='Pole Zero (us)', value=1.0, format='%.1f').classes('w-full')
                Att1=ui.number(label='Filter 1 att. [0-7]', value=1, format='%d').classes('w-full')
                Att2=ui.number(label='Filter 2 att. [0-7]', value=1, format='%d').classes('w-full')
                BL_IN_Checkbox = ui.checkbox('BL IN',value=True,on_change=plots_saving_click).classes('w-full')
                PZ_Checkbox = ui.checkbox('PZ',value=True,on_change=plots_saving_click).classes('w-full')
                Filter1_Checkbox = ui.checkbox('Filter 1',value=True,on_change=plots_saving_click).classes('w-full')
                Filter2_Checkbox = ui.checkbox('Filter 2',value=True,on_change=plots_saving_click).classes('w-full')
                BL_OUT_Checkbox = ui.checkbox('BL OUT',value=True,on_change=plots_saving_click).classes('w-full')
            
            with ui.column().classes('w-1/8 items-center '):
                html.b('Oscilloscope')
                
                 
                line_updates = ui.timer(UI_TIMER_REFRESH_PERIOD, update_scope_traces, active=False)
                def scope_switch_changed():
                    digitizer.reset_pulse_height_spectrum(tube_number.value)
                    if scope_switch.value:
                        reset_scope_noise_spectra()

                scope_switch = ui.switch('Run / Stop',on_change=scope_switch_changed).bind_value_to(line_updates,'active')
                tabs.on_value_change(on_tab_change)
                ui.label('Scope trigger threshold [mV]')
                #scope_threshold_slider = ui.slider(min=0, max=2**16, value=14000)
                scope_threshold_slider = ui.slider(min=-1000, max=1000, value=50, step=1)
                ui.label().bind_text_from(scope_threshold_slider, 'value')
                scope_trigger_mode=ui.select(label='Scope trigger mode',options=["disabled", "self", "analog", "ext", "digital" ], value="self").classes('w-full')
                #scope_trigger_edge=ui.select(label='Scoppe trigger edge',options=["Rising", "Falling" ], value="Rising").classes('w-full')
                scope_trig_ch_button =  ui.select(label='Scope trigger channel',options=["Channel A","Channel B"], value="Channel A").classes('w-full')
                scope_tube_number=ui.number(label='Tube number', min=1,max=config.det.nb_of_tubes,value=1, format='%d').classes('w-full').bind_value(tube_number)
                an_mon_sel_options=["signal with corrected offset and polarity",
                "signal with corrected offset only",
                "main filter output",
                "sum of both side main filter output",
                "peak detector output",
                "peak detector output on sum signal",
                "input baseline correction algorithm output",
                "pz algorithm output",
                "first filter algorithm output (divided by 2)",
                "second filter algorithm output (divided by 2)",
                "output baseline algorithm output (divided by 2)"]
                Probe_Selection = ui.select(label='Probe selection',options=an_mon_sel_options, value=an_mon_sel_options[2]).classes('w-full')
                decimation_factor =ui.number(label='Decimation fator', value=0, format='%d').classes('w-full')
                
                # File saving parameters
                def traces_autosave_click(): 
                    match traces_autosave_checkbox.value:
                        case 0:
                            traces_path.visible=False
                            traces_subpath.visible=False
                            number_of_traces_input.visible=False
                        case 1: 
                            traces_path.visible=True
                            traces_subpath.visible=True
                            number_of_traces_input.visible=True
                    ui.update
                    return
                
                traces_autosave_checkbox = ui.checkbox('Save traces',value=False,on_change=traces_autosave_click)
                spectra_autosave_checkbox = ui.checkbox('Save spectra',value=False,on_change=traces_autosave_click)
                traces_filename = ui.input(label='Filename prefix', value='trace_').classes('w-full')

                
                number_of_traces_input = ui.number(label='Number of traces', value=10, format='%d').classes('w-full')
                traces_subpath=ui.input(label='Subpath',value=config.det.name + '_' +str(config.det.SN).zfill(2)  +'/' + str(date.today())+'/traces/',
                validation={'Input too long': lambda value: len(value) < 50})
                traces_path=ui.input(label='Path',value=config.path,
                validation={'Input too long': lambda value: len(value) < 50})
                number_of_traces_input.visible=False
                traces_filename.visible=False

                traces_path.visible=False
                traces_subpath.visible=False
            
            #with ui.column().classes('w-3/8 justify-center no-wrap'): 
            with ui.column().classes('w-5/8 no-wrap items-center justify-center'):
                #stats_or_spectra_toggle = ui.toggle(['Filter input/output','Digital signals','Statistics', 'A+B pulse height spectrum'], value='Filter input/output').classes('justify-center no-wrap')
                stats_or_spectra_toggle = ui.toggle(['Filter input/output','Digital signals','Statistics', 'Pulse height spectra', 'Noise spectrum'], value='Filter input/output').classes('justify-center no-wrap')

                with ui.row().classes('w-full no-wrap'):

                    with ui.column().classes('w-1/2 no-wrap items-center justify-center'):
                        scope_plot_initial_time = 1E6 * np.arange(digitizer.custom_packet_buffer_size) / digitizer.ADC_sampling_freq
                        scope_plot_initial_values = np.zeros_like(scope_plot_initial_time)
                        analog_input_line_plot = ui.plotly(create_scope_line_figure(
                            scope_plot_initial_time,
                            [scope_plot_initial_values, scope_plot_initial_values],
                            ['Ch A', 'Ch B'],
                            "Filter input signals (Tube "+str(tube_number.value)+')',
                            "Micro-seconds",
                            "mV",
                        )).classes('w-full')

                        with ui.dialog() as filter_input_axis_dialog, ui.card().classes('w-80 axis-limit-dialog'):
                            ui.label('Filter input axis limits').classes('axis-limit-dialog-handle cursor-move select-none')
                            with ui.row().classes('w-full no-wrap'):
                                filter_input_x_min = ui.number(
                                    label='X min',
                                    value=None,
                                    format='%.2f',
                                    on_change=lambda: update_scope_axis_range(
                                        analog_input_line_plot, 'x', filter_input_x_min, filter_input_x_max
                                    ),
                                ).classes('w-1/2').props('dense')
                                filter_input_x_max = ui.number(
                                    label='X max',
                                    value=None,
                                    format='%.2f',
                                    on_change=lambda: update_scope_axis_range(
                                        analog_input_line_plot, 'x', filter_input_x_min, filter_input_x_max
                                    ),
                                ).classes('w-1/2').props('dense')
                            with ui.row().classes('w-full no-wrap'):
                                filter_input_y_min = ui.number(
                                    label='Y min',
                                    value=None,
                                    format='%.2f',
                                    on_change=lambda: update_scope_axis_range(
                                        analog_input_line_plot, 'y', filter_input_y_min, filter_input_y_max
                                    ),
                                ).classes('w-1/2').props('dense')
                                filter_input_y_max = ui.number(
                                    label='Y max',
                                    value=None,
                                    format='%.2f',
                                    on_change=lambda: update_scope_axis_range(
                                        analog_input_line_plot, 'y', filter_input_y_min, filter_input_y_max
                                    ),
                                ).classes('w-1/2').props('dense')
                            with ui.row().classes('w-full justify-between'):
                                ui.button(
                                    'Auto adjust',
                                    on_click=lambda: auto_adjust_scope_axis_ranges(
                                        analog_input_line_plot,
                                        filter_input_x_min,
                                        filter_input_x_max,
                                        filter_input_y_min,
                                        filter_input_y_max,
                                    ),
                                ).props('flat')
                                ui.button('Close', on_click=filter_input_axis_dialog.close).props('flat')
                        add_scope_channel_controls(
                            analog_input_line_plot,
                            axis_limits_callback=lambda: open_scope_axis_dialog(
                                filter_input_axis_dialog,
                                analog_input_line_plot,
                                filter_input_x_min,
                                filter_input_x_max,
                                filter_input_y_min,
                                filter_input_y_max,
                            ),
                        )

                        with ui.row().classes('no-wrap items-center justify-center').bind_visibility_from(stats_or_spectra_toggle, 'value', lambda v: 'Statistics' in v):
                            
                            with ui.column().classes('w-1/2 no-wrap items-center justify-center'): 
                                html.b('Noise [mV rms]')
                                rms_val_ch1=ui.number(label='Channel A input :', value=0.0, format='%.2f').classes('w-full')
                                rms_val_ch2=ui.number(label='Channel B input :', value=0.0, format='%.2f').classes('w-full')
                            
                            with ui.column().classes('w-1/2 no-wrap items-center justify-center'): 
                                html.b('Offset [mV]')
                                mean_val_ch1=ui.number(label='Channel A input :', value=0.0, format='%.2f').classes('w-full')
                                mean_val_ch2=ui.number(label='Channel B input :', value=0.0, format='%.2f').classes('w-full')

                        input_mean_midpoint_mV = (
                            2 ** (digitizer.ADC_bit_depth - 1) * digitizer.mV_per_ADU
                            - digitizer.ADC_input_range * 1000 / 2
                        )
                        input_variance_switch = ui.switch(
                            'Expected position resolution at the filter input',
                            on_change=lambda event: toggle_scope_statistics_dialog(
                                input_variance_dialog, event
                            ),
                        ).bind_visibility_from(stats_or_spectra_toggle, 'value', lambda v: 'Statistics' in v)
                        with ui.dialog().props('seamless') as input_variance_dialog, ui.card().classes('w-[40rem] max-w-[95vw] axis-limit-dialog'):
                            ui.label('Expected position resolution at the filter input').classes(
                                'axis-limit-dialog-handle cursor-move select-none'
                            )
                            ui.label('Editable mean inputs').classes('w-full text-primary font-bold')
                            with ui.row().classes('w-full no-wrap items-center justify-center'):
                                with ui.column().classes('w-1/2 no-wrap items-center justify-center'):
                                    input_ratio_mean_a=ui.number(
                                        label='Mean A [mV]',
                                        value=input_mean_midpoint_mV,
                                        format='%.4f',
                                        on_change=lambda event: update_scope_ratio_variance_display(
                                            SCOPE_INPUT_VARIANCE_STATS,
                                            input_ratio_mean_a,
                                            input_ratio_mean_b,
                                            input_ratio_variance,
                                            input_ratio_sigma,
                                            input_ratio_fwhm,
                                            input_position_resolution,
                                        ),
                                    ).props('outlined color=primary').classes('w-full')
                                with ui.column().classes('w-1/2 no-wrap items-center justify-center'):
                                    input_ratio_mean_b=ui.number(
                                        label='Mean B [mV]',
                                        value=input_mean_midpoint_mV,
                                        format='%.4f',
                                        on_change=lambda event: update_scope_ratio_variance_display(
                                            SCOPE_INPUT_VARIANCE_STATS,
                                            input_ratio_mean_a,
                                            input_ratio_mean_b,
                                            input_ratio_variance,
                                            input_ratio_sigma,
                                            input_ratio_fwhm,
                                            input_position_resolution,
                                        ),
                                    ).props('outlined color=primary').classes('w-full')
                            with ui.row().classes('w-full no-wrap items-center justify-center'):
                                with ui.column().classes('w-1/3 no-wrap items-center justify-center'):
                                    variance_val_ch1=ui.number(label='Variance A [mV^2]', value=0.0, format='%.2f').props('readonly').classes('w-full')
                                with ui.column().classes('w-1/3 no-wrap items-center justify-center'):
                                    variance_val_ch2=ui.number(label='Variance B [mV^2]', value=0.0, format='%.2f').props('readonly').classes('w-full')
                                with ui.column().classes('w-1/3 no-wrap items-center justify-center'):
                                    covariance_val_ch1_ch2=ui.number(label='Covariance A,B [mV^2]', value=0.0, format='%.2f').props('readonly').classes('w-full')
                            with ui.row().classes('w-full no-wrap items-center justify-center'):
                                with ui.column().classes('w-1/3 no-wrap items-center justify-center'):
                                    input_ratio_variance=ui.number(
                                        label='Variance of A/(A+B) [dimensionless]',
                                        value=None,
                                        format='%.6f',
                                    ).props('readonly').classes('w-full')
                                with ui.column().classes('w-1/3 no-wrap items-center justify-center'):
                                    input_ratio_sigma=ui.number(
                                        label='Sigma of A/(A+B) [dimensionless]',
                                        value=None,
                                        format='%.6f',
                                    ).props('readonly').classes('w-full')
                                with ui.column().classes('w-1/3 no-wrap items-center justify-center'):
                                    input_ratio_fwhm=ui.number(
                                        label='FWHM of A/(A+B) [dimensionless]',
                                        value=None,
                                        format='%.6f',
                                    ).props('readonly').classes('w-full')
                            input_position_resolution=ui.label(
                                'Position resolution Δl/l: --'
                            ).classes('w-full text-center text-red-600 font-bold text-lg')
                            ui.button(
                                'Close',
                                on_click=lambda: close_scope_statistics_dialog(
                                    input_variance_dialog, input_variance_switch
                                ),
                            ).props('flat')

                        scope_spectrum_bins = np.arange(512)
                        scope_spectrum_initial_values = np.zeros_like(scope_spectrum_bins)
                        spectra_plot_vin = ui.plotly(create_scope_line_figure(
                            scope_spectrum_bins,
                            [scope_spectrum_initial_values, scope_spectrum_initial_values],
                            ['Ch A', 'Ch B'],
                            "Filter input pulse height spectrum (Tube "+str(tube_number.value)+')',
                            "ADU",
                            "Counts",
                        )).classes('w-full justify-center no-wrap').bind_visibility_from(stats_or_spectra_toggle, 'value', lambda v: 'Pulse height spectra' in v)

                        with ui.dialog() as spectra_vin_axis_dialog, ui.card().classes('w-80 axis-limit-dialog'):
                            ui.label('Filter input spectrum limits').classes('axis-limit-dialog-handle cursor-move select-none')
                            with ui.row().classes('w-full no-wrap'):
                                phs_min_vin = ui.number(
                                    label='X min (ADU)',
                                    value=10,
                                    format='%d',
                                    on_change=update_scope_spectra,
                                ).classes('w-1/2').props('dense')
                                phs_max_vin = ui.number(
                                    label='X max (ADU)',
                                    value=2**digitizer.ADC_bit_depth,
                                    format='%d',
                                    on_change=update_scope_spectra,
                                ).classes('w-1/2').props('dense')
                            with ui.row().classes('w-full no-wrap'):
                                phs_vin_y_min = ui.number(
                                    label='Y min',
                                    value=None,
                                    format='%.2f',
                                    on_change=lambda: update_scope_axis_range(
                                        spectra_plot_vin, 'y', phs_vin_y_min, phs_vin_y_max
                                    ),
                                ).classes('w-1/2').props('dense')
                                phs_vin_y_max = ui.number(
                                    label='Y max',
                                    value=None,
                                    format='%.2f',
                                    on_change=lambda: update_scope_axis_range(
                                        spectra_plot_vin, 'y', phs_vin_y_min, phs_vin_y_max
                                    ),
                                ).classes('w-1/2').props('dense')
                            with ui.row().classes('w-full justify-between'):
                                ui.button(
                                    'Auto adjust',
                                    on_click=lambda: auto_adjust_scope_phs_axis_ranges(
                                        spectra_plot_vin,
                                        phs_min_vin,
                                        phs_max_vin,
                                        phs_vin_y_min,
                                        phs_vin_y_max,
                                        2**digitizer.ADC_bit_depth,
                                    ),
                                ).props('flat')
                                ui.button('Close', on_click=spectra_vin_axis_dialog.close).props('flat')
                        inv_spectra_switch_vin = add_scope_channel_controls(
                            spectra_plot_vin,
                            stats_or_spectra_toggle,
                            'Pulse height spectra',
                            lambda: open_scope_phs_axis_dialog(
                                spectra_vin_axis_dialog,
                                spectra_plot_vin,
                                phs_vin_y_min,
                                phs_vin_y_max,
                            ),
                            extra_control_factory=lambda: ui.switch('INV', on_change=lambda: reset_spectra()),
                        )

                    #with ui.column().classes('w-1/2 no-wrap items-center justify-center'):
                        noise_spectrum_bins = np.fft.rfftfreq(
                            digitizer.custom_packet_buffer_size,
                            d=digitizer.sampling_rate * (int(decimation_factor.value) + 1),
                        )[1:]
                        noise_spectrum_initial_values = np.zeros_like(noise_spectrum_bins)
                        noise_spectrum_plot_vin = ui.plotly(create_scope_line_figure(
                            noise_spectrum_bins,
                            [noise_spectrum_initial_values, noise_spectrum_initial_values],
                            ['Ch A', 'ChB'],
                            "Filter input noise spectra",
                            "Frequency [Hz]",
                            "Power",
                        )).classes('w-full').bind_visibility_from(stats_or_spectra_toggle, 'value', lambda v: 'Noise spectrum' in v)

                        with ui.dialog() as noise_spectrum_vin_axis_dialog, ui.card().classes('w-80 items-center axis-limit-dialog'):
                            ui.label('Filter input noise spectrum limits').classes('w-full text-center axis-limit-dialog-handle cursor-move select-none')
                            with ui.row().classes('w-full no-wrap justify-center'):
                                noise_vin_x_min = ui.number(
                                    label='X min (Hz)',
                                    value=None,
                                    format='%.2f',
                                    on_change=lambda: update_scope_axis_range(
                                        noise_spectrum_plot_vin, 'x', noise_vin_x_min, noise_vin_x_max
                                    ),
                                ).classes('w-1/2').props('dense')
                                noise_vin_x_max = ui.number(
                                    label='X max (Hz)',
                                    value=None,
                                    format='%.2f',
                                    on_change=lambda: update_scope_axis_range(
                                        noise_spectrum_plot_vin, 'x', noise_vin_x_min, noise_vin_x_max
                                    ),
                                ).classes('w-1/2').props('dense')
                            with ui.row().classes('w-full no-wrap justify-center'):
                                noise_vin_y_min = ui.number(
                                    label='Y min',
                                    value=None,
                                    format='%.2f',
                                    on_change=lambda: update_scope_axis_range(
                                        noise_spectrum_plot_vin, 'y', noise_vin_y_min, noise_vin_y_max
                                    ),
                                ).classes('w-1/2').props('dense')
                                noise_vin_y_max = ui.number(
                                    label='Y max',
                                    value=None,
                                    format='%.2f',
                                    on_change=lambda: update_scope_axis_range(
                                        noise_spectrum_plot_vin, 'y', noise_vin_y_min, noise_vin_y_max
                                    ),
                                ).classes('w-1/2').props('dense')
                            with ui.row().classes('w-full justify-center gap-2'):
                                ui.button(
                                    'Auto adjust',
                                    on_click=lambda: auto_adjust_scope_axis_ranges(
                                        noise_spectrum_plot_vin,
                                        noise_vin_x_min,
                                        noise_vin_x_max,
                                        noise_vin_y_min,
                                        noise_vin_y_max,
                                    ),
                                ).props('flat')
                                ui.button('Close', on_click=noise_spectrum_vin_axis_dialog.close).props('flat')
                        add_scope_channel_controls(
                            noise_spectrum_plot_vin,
                            stats_or_spectra_toggle,
                            'Noise spectrum',
                            lambda: open_scope_axis_dialog(
                                noise_spectrum_vin_axis_dialog,
                                noise_spectrum_plot_vin,
                                noise_vin_x_min,
                                noise_vin_x_max,
                                noise_vin_y_min,
                                noise_vin_y_max,
                            ),
                        )

                    with ui.column().classes('w-1/2 no-wrap items-center justify-center'):


                        analog_output_line_plot = ui.plotly(create_scope_line_figure(
                            scope_plot_initial_time,
                            [scope_plot_initial_values, scope_plot_initial_values],
                            ['Ch A', 'Ch B'],
                            "Filter output signals (Tube "+str(tube_number.value)+')',
                            "Micro-seconds",
                            "ADU",
                        )).classes('w-full')

                        with ui.dialog() as filter_output_axis_dialog, ui.card().classes('w-80 axis-limit-dialog'):
                            ui.label('Filter output axis limits').classes('axis-limit-dialog-handle cursor-move select-none')
                            with ui.row().classes('w-full no-wrap'):
                                filter_output_x_min = ui.number(
                                    label='X min',
                                    value=None,
                                    format='%.2f',
                                    on_change=lambda: update_scope_axis_range(
                                        analog_output_line_plot, 'x', filter_output_x_min, filter_output_x_max
                                    ),
                                ).classes('w-1/2').props('dense')
                                filter_output_x_max = ui.number(
                                    label='X max',
                                    value=None,
                                    format='%.2f',
                                    on_change=lambda: update_scope_axis_range(
                                        analog_output_line_plot, 'x', filter_output_x_min, filter_output_x_max
                                    ),
                                ).classes('w-1/2').props('dense')
                            with ui.row().classes('w-full no-wrap'):
                                filter_output_y_min = ui.number(
                                    label='Y min',
                                    value=None,
                                    format='%.2f',
                                    on_change=lambda: update_scope_axis_range(
                                        analog_output_line_plot, 'y', filter_output_y_min, filter_output_y_max
                                    ),
                                ).classes('w-1/2').props('dense')
                                filter_output_y_max = ui.number(
                                    label='Y max',
                                    value=None,
                                    format='%.2f',
                                    on_change=lambda: update_scope_axis_range(
                                        analog_output_line_plot, 'y', filter_output_y_min, filter_output_y_max
                                    ),
                                ).classes('w-1/2').props('dense')
                            with ui.row().classes('w-full justify-between'):
                                ui.button(
                                    'Auto adjust',
                                    on_click=lambda: auto_adjust_scope_axis_ranges(
                                        analog_output_line_plot,
                                        filter_output_x_min,
                                        filter_output_x_max,
                                        filter_output_y_min,
                                        filter_output_y_max,
                                    ),
                                ).props('flat')
                                ui.button('Close', on_click=filter_output_axis_dialog.close).props('flat')
                        add_scope_channel_controls(
                            analog_output_line_plot,
                            axis_limits_callback=lambda: open_scope_axis_dialog(
                                filter_output_axis_dialog,
                                analog_output_line_plot,
                                filter_output_x_min,
                                filter_output_x_max,
                                filter_output_y_min,
                                filter_output_y_max,
                            ),
                        )

                        with ui.row().classes('no-wrap items-center justify-center').bind_visibility_from(stats_or_spectra_toggle, 'value', lambda v: 'Statistics' in v):
                            
                            with ui.column().classes('w-1/2 no-wrap items-center justify-center'): 

                                html.b('Noise [ADUs rms]')
                                rms_val_ch3=ui.number(label='Channel A output :', value=0.0, format='%.2f').classes('w-full')
                                rms_val_ch4=ui.number(label='Channel B output :', value=0.0, format='%.2f').classes('w-full')
                            
                            with ui.column().classes('w-1/2 no-wrap items-center justify-center'): 

                                html.b('Offset [ADUs]')
                                mean_val_ch3=ui.number(label='Channel A output :', value=0.0, format='%.2f').classes('w-full')
                                mean_val_ch4=ui.number(label='Channel B ouput :', value=0.0, format='%.2f').classes('w-full')

                        output_variance_switch = ui.switch(
                            'Expected position resolution at the filter output',
                            on_change=lambda event: toggle_scope_statistics_dialog(
                                output_variance_dialog, event
                            ),
                        ).bind_visibility_from(stats_or_spectra_toggle, 'value', lambda v: 'Statistics' in v)
                        with ui.dialog().props('seamless') as output_variance_dialog, ui.card().classes('w-[40rem] max-w-[95vw] axis-limit-dialog'):
                            ui.label(
                                'Expected position resolution at the filter output'
                            ).classes(
                                'axis-limit-dialog-handle cursor-move select-none'
                            )
                            ui.label('Editable mean inputs').classes('w-full text-primary font-bold')
                            with ui.row().classes('w-full no-wrap items-center justify-center'):
                                with ui.column().classes('w-1/2 no-wrap items-center justify-center'):
                                    output_ratio_mean_a=ui.number(
                                        label='Mean A [ADU]',
                                        value=2 ** (digitizer.filter_output_bit_depth - 1),
                                        step=1,
                                        format='%.0f',
                                        on_change=lambda event: update_scope_ratio_variance_display(
                                            SCOPE_OUTPUT_VARIANCE_STATS,
                                            output_ratio_mean_a,
                                            output_ratio_mean_b,
                                            output_ratio_variance,
                                            output_ratio_sigma,
                                            output_ratio_fwhm,
                                            output_position_resolution,
                                        ),
                                    ).props('outlined color=primary').classes('w-full')
                                with ui.column().classes('w-1/2 no-wrap items-center justify-center'):
                                    output_ratio_mean_b=ui.number(
                                        label='Mean B [ADU]',
                                        value=2 ** (digitizer.filter_output_bit_depth - 1),
                                        step=1,
                                        format='%.0f',
                                        on_change=lambda event: update_scope_ratio_variance_display(
                                            SCOPE_OUTPUT_VARIANCE_STATS,
                                            output_ratio_mean_a,
                                            output_ratio_mean_b,
                                            output_ratio_variance,
                                            output_ratio_sigma,
                                            output_ratio_fwhm,
                                            output_position_resolution,
                                        ),
                                    ).props('outlined color=primary').classes('w-full')
                            with ui.row().classes('w-full no-wrap items-center justify-center'):
                                with ui.column().classes('w-1/3 no-wrap items-center justify-center'):
                                    variance_val_ch3=ui.number(label='Variance A [ADU^2]', value=0.0, format='%.2f').props('readonly').classes('w-full')
                                with ui.column().classes('w-1/3 no-wrap items-center justify-center'):
                                    variance_val_ch4=ui.number(label='Variance B [ADU^2]', value=0.0, format='%.2f').props('readonly').classes('w-full')
                                with ui.column().classes('w-1/3 no-wrap items-center justify-center'):
                                    covariance_val_ch3_ch4=ui.number(label='Covariance A,B [ADU^2]', value=0.0, format='%.2f').props('readonly').classes('w-full')
                            with ui.row().classes('w-full no-wrap items-center justify-center'):
                                with ui.column().classes('w-1/3 no-wrap items-center justify-center'):
                                    output_ratio_variance=ui.number(
                                        label='Variance of A/(A+B) [dimensionless]',
                                        value=None,
                                        format='%.6f',
                                    ).props('readonly').classes('w-full')
                                with ui.column().classes('w-1/3 no-wrap items-center justify-center'):
                                    output_ratio_sigma=ui.number(
                                        label='Sigma of A/(A+B) [dimensionless]',
                                        value=None,
                                        format='%.6f',
                                    ).props('readonly').classes('w-full')
                                with ui.column().classes('w-1/3 no-wrap items-center justify-center'):
                                    output_ratio_fwhm=ui.number(
                                        label='FWHM of A/(A+B) [dimensionless]',
                                        value=None,
                                        format='%.6f',
                                    ).props('readonly').classes('w-full')
                            output_position_resolution=ui.label(
                                'Position resolution Δl/l: --'
                            ).classes('w-full text-center text-red-600 font-bold text-lg')
                            ui.button(
                                'Close',
                                on_click=lambda: close_scope_statistics_dialog(
                                    output_variance_dialog, output_variance_switch
                                ),
                            ).props('flat')

                        digital_plot_series = [scope_plot_initial_values] * 4
                        digital_line_plot = ui.plotly(create_scope_line_figure(
                            scope_plot_initial_time,
                            digital_plot_series,
                            ['Filter trigger', 'Scope over thresh.', 'Gate', 'Energy ready'],
                            "Digital signals",
                            "Micro-seconds",
                            "0/1",
                        )).classes('w-full').bind_visibility_from(stats_or_spectra_toggle, 'value', lambda v: 'Digital signals' in v)
                        digital_line_plot.figure.update_layout(
                            legend=dict(
                                x=0.99,
                                y=0.99,
                                xanchor='right',
                                yanchor='top',
                                bgcolor='rgba(255,255,255,0.65)',
                            )
                        )
                        digital_line_plot.update()

                        reset_spectra_button=ui.button(text='Reset spectra',on_click=lambda:digitizer.reset_pulse_height_spectrum(tube_number.value)).bind_visibility_from(stats_or_spectra_toggle, 'value', lambda v: 'A+B pulse height spectrum' in v)
                        spectra_plot_vout = ui.plotly(create_scope_line_figure(
                            scope_spectrum_bins,
                            [scope_spectrum_initial_values, scope_spectrum_initial_values],
                            ['Ch A', 'Ch B'],
                            "Filter output pulse height spectrum (Tube "+str(tube_number.value)+')',
                            "ADU",
                            "Counts",
                        )).classes('w-full justify-center no-wrap').bind_visibility_from(stats_or_spectra_toggle, 'value', lambda v: 'Pulse height spectra' in v)


                        with ui.dialog() as spectra_vout_axis_dialog, ui.card().classes('w-80 axis-limit-dialog'):
                            ui.label('Filter output spectrum limits').classes('axis-limit-dialog-handle cursor-move select-none')
                            with ui.row().classes('w-full no-wrap'):
                                phs_min_vout = ui.number(
                                    label='X min (ADU)',
                                    value=1000,
                                    format='%d',
                                    on_change=update_scope_spectra,
                                ).classes('w-1/2').props('dense')
                                phs_max_vout = ui.number(
                                    label='X max (ADU)',
                                    value=2**digitizer.filter_output_bit_depth,
                                    format='%d',
                                    on_change=update_scope_spectra,
                                ).classes('w-1/2').props('dense')
                            with ui.row().classes('w-full no-wrap'):
                                phs_vout_y_min = ui.number(
                                    label='Y min',
                                    value=None,
                                    format='%.2f',
                                    on_change=lambda: update_scope_axis_range(
                                        spectra_plot_vout, 'y', phs_vout_y_min, phs_vout_y_max
                                    ),
                                ).classes('w-1/2').props('dense')
                                phs_vout_y_max = ui.number(
                                    label='Y max',
                                    value=None,
                                    format='%.2f',
                                    on_change=lambda: update_scope_axis_range(
                                        spectra_plot_vout, 'y', phs_vout_y_min, phs_vout_y_max
                                    ),
                                ).classes('w-1/2').props('dense')
                            with ui.row().classes('w-full justify-between'):
                                ui.button(
                                    'Auto adjust',
                                    on_click=lambda: auto_adjust_scope_phs_axis_ranges(
                                        spectra_plot_vout,
                                        phs_min_vout,
                                        phs_max_vout,
                                        phs_vout_y_min,
                                        phs_vout_y_max,
                                        2**digitizer.filter_output_bit_depth,
                                    ),
                                ).props('flat')
                                ui.button('Close', on_click=spectra_vout_axis_dialog.close).props('flat')
                        add_scope_channel_controls(
                            spectra_plot_vout,
                            stats_or_spectra_toggle,
                            'Pulse height spectra',
                            lambda: open_scope_phs_axis_dialog(
                                spectra_vout_axis_dialog,
                                spectra_plot_vout,
                                phs_vout_y_min,
                                phs_vout_y_max,
                            ),
                        )

                        noise_spectrum_plot_vout = ui.plotly(create_scope_line_figure(
                            noise_spectrum_bins,
                            [noise_spectrum_initial_values, noise_spectrum_initial_values],
                            ['Ch A', 'Cha B'],
                            "Filter output noise spectra",
                            "Frequency [Hz]",
                            "Power",
                        )).classes('w-full').bind_visibility_from(stats_or_spectra_toggle, 'value', lambda v: 'Noise spectrum' in v)

                        with ui.dialog() as noise_spectrum_vout_axis_dialog, ui.card().classes('w-80 items-center axis-limit-dialog'):
                            ui.label('Filter output noise spectrum limits').classes('w-full text-center axis-limit-dialog-handle cursor-move select-none')
                            with ui.row().classes('w-full no-wrap justify-center'):
                                noise_vout_x_min = ui.number(
                                    label='X min (Hz)',
                                    value=None,
                                    format='%.2f',
                                    on_change=lambda: update_scope_axis_range(
                                        noise_spectrum_plot_vout, 'x', noise_vout_x_min, noise_vout_x_max
                                    ),
                                ).classes('w-1/2').props('dense')
                                noise_vout_x_max = ui.number(
                                    label='X max (Hz)',
                                    value=None,
                                    format='%.2f',
                                    on_change=lambda: update_scope_axis_range(
                                        noise_spectrum_plot_vout, 'x', noise_vout_x_min, noise_vout_x_max
                                    ),
                                ).classes('w-1/2').props('dense')
                            with ui.row().classes('w-full no-wrap justify-center'):
                                noise_vout_y_min = ui.number(
                                    label='Y min',
                                    value=None,
                                    format='%.2f',
                                    on_change=lambda: update_scope_axis_range(
                                        noise_spectrum_plot_vout, 'y', noise_vout_y_min, noise_vout_y_max
                                    ),
                                ).classes('w-1/2').props('dense')
                                noise_vout_y_max = ui.number(
                                    label='Y max',
                                    value=None,
                                    format='%.2f',
                                    on_change=lambda: update_scope_axis_range(
                                        noise_spectrum_plot_vout, 'y', noise_vout_y_min, noise_vout_y_max
                                    ),
                                ).classes('w-1/2').props('dense')
                            with ui.row().classes('w-full justify-center gap-2'):
                                ui.button(
                                    'Auto adjust',
                                    on_click=lambda: auto_adjust_scope_axis_ranges(
                                        noise_spectrum_plot_vout,
                                        noise_vout_x_min,
                                        noise_vout_x_max,
                                        noise_vout_y_min,
                                        noise_vout_y_max,
                                    ),
                                ).props('flat')
                                ui.button('Close', on_click=noise_spectrum_vout_axis_dialog.close).props('flat')
                        add_scope_channel_controls(
                            noise_spectrum_plot_vout,
                            stats_or_spectra_toggle,
                            'Noise spectrum',
                            lambda: open_scope_axis_dialog(
                                noise_spectrum_vout_axis_dialog,
                                noise_spectrum_plot_vout,
                                noise_vout_x_min,
                                noise_vout_x_max,
                                noise_vout_y_min,
                                noise_vout_y_max,
                            ),
                        )


    # GUI menu "Electronic noise"
    with ui.tab_panel('n'):
        with ui.row().classes('w-full no-wrap'):
            with ui.column().classes('w-1/3'):
                    noise_meas_button=noise_ToggleButton(text='Start').classes('w-full')
                    number_of_traces_per_tube_input = ui.number(label='Number of scope traces per tube', value=5, format='%d').classes('w-full').bind_value(number_of_traces_input, 'value') 
                    noise_subpath=ui.input(label='Subpath',value=config.det.name + '_' +str(config.det.SN).zfill(2)  +'/' + str(date.today())+'/elec_noise/',
                    validation={'Input too long': lambda value: len(value) < 50}).classes('w-full')
                    noise_path=ui.input(label='Path',
                    validation={'Input too long': lambda value: len(value) < 50}).bind_value(path,'value').classes('w-full')
            with ui.column().classes('w-full justify-center no-wrap items-center'):
                fig_noise_and_offset_vin=[px.line(np.zeros([config.det.nb_of_tubes,2]),markers=True),px.line(np.zeros([config.det.nb_of_tubes,2]),markers=True)] 
                fig_noise_and_offset_vout=fig_noise_and_offset_vin
                noise_or_offset_toggle = ui.toggle(['RMS noise','Offsets'], value='RMS noise').classes('justify-center no-wrap')
                with ui.row().classes('w-full justify-center no-wrap items-center'):
                    #FIG_NOISE_AND_OFFSET=ui.plotly(fig_noise_and_offset[0]).classes('w-full justify-center no-wrap')
                    FIG_NOISE_AND_OFFSET_VIN=ui.plotly(fig_noise_and_offset_vin[0]).classes('w-1/2 justify-center items-center no-wrap')
                    FIG_NOISE_AND_OFFSET_VOUT=ui.plotly(fig_noise_and_offset_vout[0]).classes('w-1/2 justify-center items-center no-wrap')
                #p=ui.pagination(1,2,direction_links=True,on_change=update_fig_noise_and_offset).classes('w-full justify-center no-wrap')
                FIG_NOISE_AND_OFFSET_VIN.set_visibility(True)
                FIG_NOISE_AND_OFFSET_VOUT.set_visibility(True)

    # # GUI menu "Gain uniformity"
    # #    with ui.tab_panel('g'):
    #     # to be completed

    # GUI menu "Digitizer"
    with ui.tab_panel('d'):


        with ui.row().classes('w-full no-wrap centre-items justify-center'):
            with ui.column().classes('w-1/4 no-wrap justify-left'):
                html.b('Detector')
                # Detector type selection
                def det_type_change():
                    config.det= next((det for det in detectors.list if det.name == det_type.value), None)
                    reset_acquisition_variables() 
                    tube_number.max = config.det.nb_of_tubes 
                    ui.notify(str(det_type.value) + " selected", timeout=0.2)
                    return     
                det_type = ui.select([det.name for det in detectors.list],label='Detector',value=config.det.name,on_change=det_type_change).classes('w-full no-wrap justify-center')
                
                # Detector serial number selection
                def SN_change():
                    ui.notify("Serial Number modified to " + str(serial_number.value), timeout=0.2)
                    return  
                serial_number = ui.number(label='Serial Number',value=config.det.SN,on_change=SN_change).classes('w-full  no-wrap justify-center')


                html.b('Digitizer')
                shared_values = {"shared_value": "Initial Value"}
                if not config.debug_mode:
                    async def hardware_selection_changed(event):
                        global DIGITIZER_CONNECTION_ERROR, DIGITIZER_RECONNECT_IN_PROGRESS
                        if event.value == config.hardware:
                            return

                        reconnect_button.disable()
                        DIGITIZER_RECONNECT_IN_PROGRESS = True
                        try:
                            persist_hardware_selection(event.value)
                            released = await run.io_bound(digitizer.release_sdk_handles)
                            if not released:
                                persist_hardware_selection(config.hardware)
                                raise RuntimeError(
                                    digitizer.connection_error
                                    or "Could not release the current digitizer SDK"
                                )
                            importlib.reload(config)

                            hardware_selec.value = config.hardware
                            firmware_selec.options = config.firmware_options
                            firmware_selec.value = config.firmware
                            firmware_selec.update()
                            regs_def_file_selec.value = config.registers_def_file
                            set_current_register_file(config.register_filename)
                            det_type.value = config.det.name
                            serial_number.value = config.det.SN
                            tube_number.max = config.det.nb_of_tubes
                            DIGITIZER_CONNECTION_ERROR = None
                        except (ImportError, OSError, RuntimeError, SyntaxError, ValueError) as error:
                            hardware_selec.value = config.hardware
                            ui.notify(
                                f'Could not switch digitizer model: {error}',
                                type='negative',
                            )
                            return
                        finally:
                            DIGITIZER_RECONNECT_IN_PROGRESS = False
                            reconnect_button.enable()

                        await reconnect_digitizer()
                        if DIGITIZER_CONNECTION_ERROR is None:
                            ui.navigate.reload()

                    hardware_selec=ui.select(
                        label='Model',
                        options={"R5560": "R5560", "DT1260": "DT1260"},
                        value=config.hardware,
                        on_change=hardware_selection_changed,
                    ).classes('w-full  no-wrap justify-center')
                else:
                    hardware_selec=ui.select(
                        label='Model',
                        options={"R5560": "R5560", "DT1260": "DT1260"},
                        value=config.hardware,
                    ).classes('w-full  no-wrap justify-center').disable()
                firmware_selec=ui.select(label='Firmware',options=config.firmware_options, value=config.firmware).classes('w-full  no-wrap justify-center')
                regs_def_file_selec=ui.input(label='Registers definition filename', value=config.registers_def_file).classes('w-full  no-wrap justify-center')
                if not config.debug_mode:
                    async def reconnect_digitizer():
                        global DIGITIZER_CONNECTION_ERROR, DIGITIZER_RECONNECT_IN_PROGRESS
                        reconnect_button.disable()
                        DIGITIZER_RECONNECT_IN_PROGRESS = True
                        try:
                            connected = await run.io_bound(digitizer.reconnect)
                            if connected:
                                new_rows, new_columns = openRegisterFile(
                                    config.register_filename
                                )
                                reg_rows[:] = new_rows
                                reg_columns[:] = new_columns
                                table.rows = list(new_rows)
                                table.columns = reg_columns
                                table.update()
                                set_current_register_file(config.register_filename)
                                await run.io_bound(digitizer.set_registers, table)
                                DIGITIZER_CONNECTION_ERROR = None
                                update_digitizer_notification(True)
                            else:
                                DIGITIZER_CONNECTION_ERROR = digitizer.connection_error
                                update_digitizer_notification(False)
                        finally:
                            DIGITIZER_RECONNECT_IN_PROGRESS = False
                            reconnect_button.enable()

                    reconnect_button = ui.button(
                        'Reconnect to digitizer', on_click=reconnect_digitizer
                    ).classes('w-full')

            with ui.column().classes('w-1/4  no-wrap justify-center'):
                ui.label('Current register file')
                current_register_file_label = ui.label(
                    os.path.basename(config.register_filename)
                ).classes('w-full')

                def set_current_register_file(filename):
                    current_register_file_label.text = os.path.basename(filename)

                def register_settings_directory():
                    return os.path.join('registers_txt_files', config.hardware)

                def register_settings_path(filename):
                    filename = os.path.basename((filename or '').strip())
                    if not filename:
                        ui.notify('Enter a register filename', type='negative')
                        return None
                    if not filename.lower().endswith('.txt'):
                        filename += '.txt'
                    return os.path.join(register_settings_directory(), filename)

                def openRegisterFile_button_on_click():
                    directory = register_settings_directory()
                    try:
                        files = sorted(
                            filename
                            for filename in os.listdir(directory)
                            if filename.lower().endswith('.txt')
                            and os.path.isfile(os.path.join(directory, filename))
                        )
                    except OSError as error:
                        ui.notify(f'Could not list register files: {error}', type='negative')
                        return
                    if not files:
                        ui.notify(f'No .txt register files found in {directory}', type='negative')
                        return

                    open_register_file_select.options = files
                    current_filename = current_register_file_label.text
                    open_register_file_select.value = (
                        current_filename if current_filename in files else files[0]
                    )
                    open_register_file_select.update()
                    open_register_dialog.open()

                async def open_selected_register_file():
                    global DIGITIZER_CONNECTION_ERROR
                    path = register_settings_path(open_register_file_select.value)
                    if path is None:
                        return
                    if not os.path.isfile(path):
                        ui.notify(f'Register file not found: {path}', type='negative')
                        return

                    new_rows, new_columns = openRegisterFile(path)
                    reg_rows[:] = new_rows
                    reg_columns[:] = new_columns
                    table.rows = list(new_rows)
                    table.columns = reg_columns
                    table.update()
                    update_GUI_scope_settings()
                    set_current_register_file(path)
                    open_register_dialog.close()

                    if not config.debug_mode:
                        connected = await run.io_bound(
                            digitizer.check_connection, table
                        )
                        if not connected:
                            DIGITIZER_CONNECTION_ERROR = digitizer.connection_error
                            update_digitizer_notification(False)
                            ui.notify(
                                f'Register file opened, but digitizer registers could not be updated: {digitizer.connection_error}',
                                type='negative',
                            )
                            return
                        DIGITIZER_CONNECTION_ERROR = None
                        update_digitizer_notification(True)

                    await run.io_bound(digitizer.set_registers, table)
                    ui.notification(
                        f'Register file {path} opened and applied !', timeout=1
                    )

                def saveRegisterFile():
                    save_register_filename_input.value = ''
                    save_register_dialog.open()

                def save_selected_register_file():
                    path = register_settings_path(save_register_filename_input.value)
                    if path is None:
                        return
                    if os.path.exists(path):
                        ui.notify(
                            f'{path} already exists; choose a new filename',
                            type='negative',
                        )
                        return
                    table.update()
                    reg_items = ['name', 'type', 'address', 'value']
                    try:
                        with open(path, 'w', newline='') as csvfile:
                            writer = csv.writer(csvfile,delimiter=';')
                            writer.writerows([reg_items])
                            writer.writerows([
                                [row.get(item, '') for item in reg_items]
                                for row in table.rows
                            ])
                        persist_register_filename(path)
                    except (OSError, RuntimeError, ValueError) as error:
                        ui.notify(
                            f'Could not save register file or update config.py: {error}',
                            type='negative',
                        )
                        return
                    set_current_register_file(path)
                    save_register_dialog.close()
                    ui.notification("Register file "+ path + " saved !",timeout=1)
                
                with ui.dialog() as open_register_dialog, ui.card():
                    ui.label('Select a register file')
                    open_register_file_select = ui.select(
                        [], label='Register file'
                    ).classes('w-full')
                    with ui.row().classes('w-full justify-end'):
                        ui.button('Open', on_click=open_selected_register_file)
                        ui.button('Cancel', on_click=open_register_dialog.close)

                with ui.dialog() as save_register_dialog, ui.card():
                    ui.label('Save register file')
                    save_register_filename_input = ui.input(
                        label='New filename'
                    ).classes('w-full')
                    with ui.row().classes('w-full justify-end'):
                        ui.button('Save', on_click=save_selected_register_file)
                        ui.button('Cancel', on_click=save_register_dialog.close)

                open_regs_file_button=ui.button(text='open register file',on_click=openRegisterFile_button_on_click).classes('w-full')
                save_regs_file_button=ui.button(text='save register file',color='red',on_click=saveRegisterFile).classes('w-full')


                #port_selec=ui.select(label='Port',options=["eth","usb"], value="eth").classes('w-full')
                # match hardware_selec.value:
                #     case "R5560":
                #         number_of_ports=round(config.det.nb_of_tubes/16)
                #         IP_addr=[]
                #         for port_number in range(number_of_ports):
                #             IP_addr.append(ui.input(label='IP address ' + str(port_number), value=config.IP[port_number]).classes('w-1/3'))

            with ui.column().classes('w-1/2 no-wrap justify-center'):
                html.b('Registers settings')
                # Function to refresh the table after edits
                def refresh_table(reg_rows):
                    table.rows = reg_rows

                # Function to handle inline edits
                def update_cell(row_id, field, value):
                    for r in reg_rows:
                        if r['id'] == row_id:
                            r[field] = value
                            break
                    ui.notify(f"Updated row {row_id}: {field} = {value}")


                def openRegisterFile(register_filename):
                    reg_dict={};reg_rows=[];reg_items = ['name', 'type', 'address', 'value']
                    reg_columns= [
                        {'name': 'name', 'label': 'Name', 'field': 'name', 'align': 'left'},
                        {'name': 'type', 'label': 'Type', 'field': 'type', 'align': 'right'},
                        {'name': 'address', 'label': 'Address', 'field': 'address', 'align': 'right'},
                        {'name': 'value', 'label': 'Value', 'field': 'value', 'align': 'right'},
                    ]
                    try:
                        with open(register_filename, 'r') as file:
                            next(file)
                            reader = csv.reader(file, delimiter=';')
                            for row in reader:
                                if len(row) == 5:
                                    row.pop(3)  # L'index 3 correspond au quatrième élément 
                                reg_dict={reg_items[index]:value for index,value in enumerate(row)}
                                reg_dict['id'] = len(reg_rows)
                                reg_rows.append(reg_dict)
                            
                    except FileNotFoundError:
                        print("Error: File not found")
                    
                    return reg_rows,reg_columns

                # Create the table
                (reg_rows,reg_columns)=openRegisterFile(config.register_filename)
                table = ui.table(columns=reg_columns, rows=reg_rows, row_key='id', pagination=6).classes('w-full')
                

                # Editable Name column
                table.add_slot('body-cell-name', r'''
                <q-td :props="props">
                    <q-input dense v-model="props.row.name" @update:model-value="val => $parent.$emit('cell-edit', {id: props.row.id, field: 'name', value: val})" />
                </q-td>
                ''')

                # Editable Age column
                table.add_slot('body-cell-age', r'''
                <q-td :props="props">
                    <q-input type="number" dense v-model.number="props.row.age" @update:model-value="val => $parent.$emit('cell-edit', {id: props.row.id, field: 'age', value: val})" />
                </q-td>
                ''')

                # Event listeners for edits and deletes
                table.on('cell-edit', lambda e: update_cell(e.args['id'], e.args['field'], e.args['value']))
            

    # GUI menu "close"
    with ui.tab_panel('X'):
        ui.label('Close the GUI and exit the program')
        ui.button('Close', on_click=close_program).classes('w-1/8')


####################################################################################
# GUI start-up
####################################################################################
if config.debug_mode:
    digitizer.set_registers(table)
elif DIGITIZER_CONNECTION_ERROR is None:
    if digitizer.check_connection(table):
        digitizer.set_registers(table)
        update_digitizer_notification(True)
    else:
        DIGITIZER_CONNECTION_ERROR = digitizer.connection_error
        tabs.value = 'd'
update_GUI_scope_settings()
scope_settings={'tube_number':tube_number.value,'threshold_slider':scope_threshold_slider.value,'trigger_mode':scope_trigger_mode.value,'trig_ch':scope_trig_ch_button.options.index(scope_trig_ch_button.value),'decimation_factor':decimation_factor.value}
if DIGITIZER_CONNECTION_ERROR is not None:
    update_digitizer_notification(False)
if not config.debug_mode:
    ui.timer(DIGITIZER_CONNECTION_CHECK_PERIOD, check_digitizer_connection)
ui.run(reload=False)
