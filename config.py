# -*- coding: utf-8 -*-
"""
QDIV-gui configuration parameters

Created on Sat Jul 11 07:59:24 2026

@author: marchalj
"""
version="11.07.2026"

from unittest import case

import numpy as np
import detectors
detectors.show()
    
debug_mode=False
chatty=False
path = './data/'
filename = 'data'



nb_of_pixels_per_tube=1024   
GUI_refresh_period=0.25
nb_of_bins_in_spectrum=2**9
hardware='R5560' # Select the default hardware: "R5560" or "DT1260"
#hardware="DT1260"

match hardware:
    case "R5560":
        
        # R5560 digitizer parameters
        firmware_options=["cspec_rmm 2026.03.11"]
        firmware="cspec_rmm 2026.03.11"
        #TODO: use varsionapi.py to get the firmware version and the IP address of the DAQ
        match firmware:
            case "cspec_rmm 2026.03.11":
                registers_def_file='registers_json_files/R5560/cspec_rmm_2026_03_11.json'
                register_filename='registers_txt_files/R5560/R5560_1p1_1p1_5_4.txt'
        #IP=["10.128.0.50","10.128.0.51"]
        IP=["10.128.0.50"]
        det=detectors.CSPEC_module

    case "DT1260":
        # DT1260 digitizer parameters
        firmware_options=["DT1260_PSD"]
        #TODO: write a DT1260 version API to get the firmware version and the IP address of the DAQ
        firmware="DT1260_PSD"
        match firmware:
            case "DT1260_PSD":
                #register_filename='registers_txt_files/DT1260/MARMOT_7us_15nF.txt'
                register_filename='registers_txt_files/DT1260/test2.txt'
                registers_def_file='registers_json_files/DT1260/DT1260_PSD.json'
        IP=["usb:60166"]
        #IP=["usb:60167"]
        det=detectors.Single_Tube




