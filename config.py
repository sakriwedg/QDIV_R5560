# -*- coding: utf-8 -*-
"""
QDIV-gui configuration parameters

Created on Sat Jul 11 07:59:24 2026

@author: marchalj
"""
version="11.07.2026"

import numpy as np
import detectors
detectors.show()
    
debug_mode=False
chatty=False
path = './data/'
filename = 'data'
#det=detectors.CSPEC_module
det=detectors.Single_Tube

nb_of_pixels_per_tube=1024   
GUI_refresh_period=0.25
nb_of_bins_in_spectrum=2**9
#hardware="R5560" # Select the hardware: "R5560" or "dt1260"
hardware="dt1260"

match hardware:
    case "R5560":
        # R5560 digitizer parameters
        firmware="cspec_rmm 2026.03.11"
        #IP=["10.128.0.50","10.128.0.51"]
        IP=["10.128.0.50"]
        registers_def_file='RegisterFile_cspec_rmm_2026_03_11.json'
        #register_filename='registers_file_TAU_1p1us_PZ_1p1us_5_4.txt'
        register_filename='registers_file_ArCO2.txt'
        firmware_options=["cspec_rmm 2026.03.11"]

    case "dt1260":
        # DT1260 digitizer parameters
        firmware="DT1260_PSD"
        IP=["usb:60166"]
        #IP=["usb:60167"]
        registers_def_file='RegisterFile.json'
        register_filename='MARMOT_7us_15nF.txt'
        firmware_options=["DT1260_PSD"]




