# -*- coding: utf-8 -*-
"""
CAEN digitizers control functions for QDIV-gui

Created on Sat Jul 11 07:44:11 2026

@author: marchalj (ILL)
"""
version="11.07.2026"

from scisdk.scisdk import SciSDK
from scisdk.scisdk_defines import *
import math
import numpy as np
import time
import subprocess


import config # python file with QDIV_gui configuration parameters (file located in QDIV_gui folder) 

# Digitizer class
class digitizer:
    """
    Defines CAEN digitizers parameters and functions (depending on hardware and firmware)

    Attributes
    ----------
    none
        --> digitizer hardware and firmware parameters are defined in config.py

    Methods
    -------
    set_registers(self,registers_table)
    read_scope_traces(self,scope_settings)
    read_pulse_height_spectrum(self,tube_number)
    reset_pulse_height_spectrum(self,tube_number)
    configure_data_readout(self):
    def start(self)
    def stop(self)
    def read_data(self)

    """
    _instance = None

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            cls._instance = super(digitizer, cls).__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):            
        if self._initialized:
            return
        self._initialized = True
        self.connection_error = None
        self.sdk_list = []
        self.sdk_device_names = []
        self.custom_packet_buffer_list = []
        self.reconnect()

    def _configure_hardware(self):
        match config.hardware:
            case "R5560":
                self.ADC_sampling_freq=120E6 #MHz
                self.sampling_rate=1/self.ADC_sampling_freq
                self.ADC_input_range=2 #V
                self.ADC_bit_depth=14
                self.filter_output_bit_depth=16
                self.mV_per_ADU=self.ADC_input_range*1000/2**self.ADC_bit_depth
                self.custom_packet_buffer_size=1024
                self.custom_packet = "CP_ETHERNET"
            case "DT1260":
                self.ADC_sampling_freq=65E6 #MHz
                self.sampling_rate=1/self.ADC_sampling_freq
                self.ADC_input_range=2 #V
                self.ADC_bit_depth=12
                self.filter_output_bit_depth=16
                self.mV_per_ADU=self.ADC_input_range*1000/2**self.ADC_bit_depth
                self.custom_packet_buffer_size=1024
                self.custom_packet = "CP_0"
            case _:
                raise ValueError(f"Unsupported digitizer model: {config.hardware}")

        self.custom_packet_buffer_list = []

    def release_sdk_handles(self):
        errors = []
        remaining_sdks = []
        remaining_device_names = []

        for sdk, device_names in zip(self.sdk_list, self.sdk_device_names):
            for device_name in device_names:
                try:
                    result = sdk.DetachDevice(device_name)
                except Exception as error:
                    print(f"DetachDevice failed for {device_name}: {error!r}")
                else:
                    if result != 0:
                        print(
                            f"DetachDevice failed for {device_name}: code {result}"
                        )

            try:
                result = sdk.FreeLib()
            except Exception as error:
                errors.append(f"FreeLib failed: {error!r}")
                remaining_sdks.append(sdk)
                remaining_device_names.append(device_names)
            else:
                if result != 0:
                    errors.append(f"FreeLib failed: code {result}")
                    remaining_sdks.append(sdk)
                    remaining_device_names.append(device_names)

        self.sdk_list = remaining_sdks
        self.sdk_device_names = remaining_device_names
        self.custom_packet_buffer_list = []
        if errors:
            self.connection_error = "; ".join(errors)
            print(" ! " + self.connection_error)
            return False
        self.connection_error = None
        return True

    def reconnect(self):
        if self.sdk_list and not self.release_sdk_handles():
            return False
        self._configure_hardware()
        self.connection_error = None
        sdk_list = []
        sdk_device_names = []

        if not config.IP:
            self.connection_error = "No digitizer address is configured"
            print(" ! " + self.connection_error)
            self.sdk_list = sdk_list
            self.sdk_device_names = sdk_device_names
            return False

        for RJ45_port in config.IP:
            try:
                sdk = SciSDK()
            except Exception as error:
                message = f"Could not initialize digitizer SDK for {RJ45_port}: {error!r}"
                print(" ! " + message)
                self.connection_error = self.connection_error or message
                continue

            if config.hardware == "R5560":
                address = RJ45_port + ':8888'
                device_names = ("board0", "board0list")
            elif config.hardware == "DT1260":
                address = RJ45_port
                device_names = ("board0",)
                sdk_hardware_type = "DT1260".lower()
            else:
                self.connection_error = f"Unsupported digitizer model: {config.hardware}"
                print(" ! " + self.connection_error)
                self.sdk_list = sdk_list
                self.sdk_device_names = sdk_device_names
                return False
            if config.hardware == "R5560":
                sdk_hardware_type = config.hardware

            connected_device_names = []
            for device_name in device_names:
                try:
                    result = sdk.AddNewDevice(
                        address, sdk_hardware_type, config.registers_def_file, device_name
                    )
                except Exception as error:
                    message = f"AddNewDevice failed for {address}: {error!r}"
                    print(" ! " + message)
                    self.connection_error = self.connection_error or message
                    continue

                if result != 0:
                    message = f"AddNewDevice failed for {address}: code {result}"
                    print(" ! " + message)
                    self.connection_error = self.connection_error or message
                else:
                    if device_name not in connected_device_names:
                        connected_device_names.append(device_name)

            sdk_list.append(sdk)
            sdk_device_names.append(connected_device_names)

        self.sdk_list = sdk_list
        self.sdk_device_names = sdk_device_names
        if config.chatty and self.connection_error is None:
            library_version = sdk.GetLibraryVersion()
            print(f"{config.hardware} library version: {library_version}")
            print(f"{config.hardware} firmware version: {config.firmware}")
        return self.connection_error is None

    def check_connection(self, registers_table):
        if len(self.sdk_list) != len(config.IP):
            self.connection_error = "Not all configured digitizers are connected"
            return False
        if config.hardware == "R5560":
            for address in config.IP:
                try:
                    result = subprocess.run(
                        ["ping", "-n", "1", "-w", "1000", address],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=2,
                    )
                except (OSError, subprocess.TimeoutExpired) as error:
                    self.connection_error = (
                        f"Digitizer reachability check failed for {address}: {error!r}"
                    )
                    print(" ! " + self.connection_error)
                    return False

                if result.returncode != 0:
                    self.connection_error = f"Digitizer is unreachable: {address}"
                    print(" ! " + self.connection_error)
                    return False

        if not registers_table.rows:
            self.connection_error = "No register is available for the connection check"
            return False

        if config.hardware == "DT1260":
            register_name = None
            for row in registers_table.rows:
                name = row.get("name")
                if isinstance(name, str) and name.startswith("REGFILE_0_"):
                    register_name = name
                    break
        else:
            register_name = registers_table.rows[0].get("name")
        if not register_name:
            self.connection_error = "No register is available for the connection check"
            return False

        if register_name.startswith("PCFG_"):
            path = f"board0:/MMCComponents/PCFG.{register_name.removeprefix('PCFG_')}"
            read_register = lambda sdk: sdk.GetParameterInteger(path)
        elif register_name.startswith("REGFILE_0_"):
            path = (
                "board0:/MMCComponents/REGFILE_0."
                + register_name.removeprefix("REGFILE_0_")
            )
            read_register = lambda sdk: sdk.GetParameterInteger(path)
        else:
            path = f"board0:/Registers/{register_name}"
            read_register = lambda sdk: sdk.GetRegister(path)

        for address, sdk in zip(config.IP, self.sdk_list):
            try:
                result, _ = read_register(sdk)
            except Exception as error:
                self.connection_error = (
                    f"Digitizer connection check failed for {address}: {error!r}"
                )
                print(" ! " + self.connection_error)
                return False

            if result != 0:
                self.connection_error = (
                    f"Digitizer connection check failed for {address}: code {result}"
                )
                print(" ! " + self.connection_error)
                return False

        return True

    def set_registers(self,registers_table):
        match config.hardware:
            case "R5560":
                match config.firmware:
                    case "cspec_rmm 2026.03.11":
                        for i,RJ45_port in enumerate(config.IP):
                            for params in registers_table.rows: 
                                match params["type"]:
                                    case "Decimal":
                                        value_int=int(params["value"])
                                    case "Hexadecimal":
                                        value_int=int(params["value"],16)
                                # Extract register short name (there are 3 prefix cases : EMPTY, PCFG_ and FINE_OFS_)
                                if params["name"].startswith("PCFG_"):
                                    param_name = params["name"].replace("PCFG_", "")
                                    path = f"board0:/MMCComponents/PCFG.{param_name}"
                                    if config.chatty:
                                        print(f"Setting {param_name} at path {path} to value {value_int}")
                                    err = self.sdk_list[i].SetParameterInteger(path, value_int)
                                else:
                                    param_name = params["name"]
                                    path = f"board0:/Registers/{param_name}"
                                    if config.chatty:
                                        print(f"Setting {param_name} at path {path} to value {value_int}")
                                    err = self.sdk_list[i].SetRegister(path, int(value_int))    
                                    if config.chatty:
                                        err, value = self.sdk_list[i].GetRegister(path)
                                        print("Register set to {0}\n".format(value))
            case "DT1260":
                for i,RJ45_port in enumerate(config.IP):
                    for params in registers_table.rows: 
                        match params["type"]:
                            case "Decimal":
                                value_int=int(params["value"])
                            case "Hexadecimal":
                                value_int=int(params["value"],16)
                        if params["name"].startswith("REGFILE_0_"):
                            param_name = params["name"].replace("REGFILE_0_", "")
                            path = f"board0:/MMCComponents/REGFILE_0.{param_name}"
                            if config.chatty:
                                print(f"Setting {param_name} at path {path} to value {value_int}")
                            err = self.sdk_list[i].SetParameterInteger(path, value_int)
                        else:
                            param_name = params["name"]
                            path = f"board0:/Registers/{param_name}"
                            if config.chatty:
                                print(f"Setting {param_name} at path {path} to value {value_int}")
                            err = self.sdk_list[i].SetRegister(path, int(value_int))    
                            if config.chatty:
                                err, value = self.sdk_list[i].GetRegister(path)
                                print("Register set to {0}\n".format(value))

    def read_scope_traces(self,scope_settings):
        RJ45_port=math.floor((scope_settings['tube_number']-1)/16)
        sdk=self.sdk_list[RJ45_port]
        tube_number_in_port=int((scope_settings['tube_number']-1)-RJ45_port*16)
        oscilloscope_channel="Oscilloscope_"+str(tube_number_in_port)
        res = sdk.SetParameterString("board0:/MMCComponents/"+oscilloscope_channel+".data_processing","decode")
        res = sdk.SetParameterInteger("board0:/MMCComponents/"+oscilloscope_channel+".trigger_level", round(scope_settings['threshold_slider']/self.mV_per_ADU+(2**self.ADC_bit_depth)/2))
        res = sdk.SetParameterString("board0:/MMCComponents/"+oscilloscope_channel+".trigger_mode",scope_settings['trigger_mode'])
        res = sdk.SetParameterInteger("board0:/MMCComponents/"+oscilloscope_channel+".trigger_channel",scope_settings['trig_ch'])
        res = sdk.SetParameterInteger("board0:/MMCComponents/"+oscilloscope_channel+".pretrigger", 500 if config.hardware == "DT1260" else 500)
        res = sdk.SetParameterInteger("board0:/MMCComponents/"+oscilloscope_channel+".decimator", int(scope_settings['decimation_factor']))
        res = sdk.SetParameterString("board0:/MMCComponents/"+oscilloscope_channel+".acq_mode", "blocking")
        #res = sdk.SetParameterInteger("board0:/MMCComponents/"+oscilloscope_channel+".timeout", 3000 if config.hardware == "DT1260" else 500)
        res = sdk.SetParameterInteger("board0:/MMCComponents/"+oscilloscope_channel+".timeout", 500 if config.hardware == "DT1260" else 500)
        # allocate buffer for oscilloscope
        res, buf_osc = sdk.AllocateBuffer("board0:/MMCComponents/"+oscilloscope_channel)
        res_osc, buf_osc_local = sdk.ReadData("board0:/MMCComponents/"+oscilloscope_channel, buf_osc)

        if res_osc == 0:
            # -------- ANALOG --------
            samples = buf_osc_local.info.samples_analog
            channels = buf_osc_local.info.channels
            analog_time_axis=(1E6*np.arange(samples)/(self.ADC_sampling_freq))*(scope_settings['decimation_factor']+1)
            analog_traces = np.zeros([channels,samples])
            for ch in range(channels):
                start = ch * samples
                end = start + samples
                data = [buf_osc_local.analog[i] & 0xFFFF for i in range(start, end)]
                analog_traces[ch]=data
            # -------- DIGITAL --------
            samples = buf_osc_local.info.samples_digital
            tracks = buf_osc_local.info.tracks_digital_per_channel
            DIGITAL_CHANNEL=2
            #digital_time_axis=np.arange(samples)/(ADC_SAMPLING_FREQ)
            digital_traces = np.zeros([tracks,samples])
            for d in range(tracks):
                digital_wave = []
                for i in range(samples):
                    index = DIGITAL_CHANNEL * tracks * samples + d * samples + i
                    raw = buf_osc_local.digital[index] & 0xFF
                    bit = raw & 1
                    digital_wave.append(0.5 * bit + (tracks - d - 1))
                digital_traces[d, :] = digital_wave
        else:
            analog_time_axis=[]
            analog_traces=[]
            digital_traces=[]
        return(res_osc,analog_time_axis,analog_traces,digital_traces)

    def read_pulse_height_spectrum(self,tube_number):
        RJ45_port=math.floor((tube_number-1)/16)
        sdk=self.sdk_list[RJ45_port]
        tube_number_in_port=int((tube_number-1)-RJ45_port*16)
        spectrum_channel="Spectrum_"+str(tube_number_in_port)
        # Acquire spectra
        sdk.SetRegister("board0:/Registers/noisepower", 100)
        sdk.SetRegister("board0:/Registers/centroid", 1000)
        # set board parameters
        sdk.SetParameterString("board0:/MMCComponents/" +  spectrum_channel  + ".rebin", "0")
        sdk.SetParameterString("board0:/MMCComponents/"  + spectrum_channel   + ".limitmode", "freerun")
        sdk.SetParameterString("board0:/MMCComponents/" +  spectrum_channel +  ".limit", "100")
        sdk.SetParameterString("board0:/MMCComponents/" +  spectrum_channel  + ".min", "0")
        sdk.SetParameterString("board0:/MMCComponents/" +  spectrum_channel  + ".max", "2**16")
        # execute command start
        sdk.ExecuteCommand("board0:/MMCComponents/" + spectrum_channel +".start", "")
        # allocate buffer
        res, buf = sdk.AllocateBuffer("board0:/MMCComponents/"+spectrum_channel)
        res, buf = sdk.ReadData("board0:/MMCComponents/"+spectrum_channel, buf)# read data from board
        if res == 0:
            bins = []
            phs = []
            for index in range(buf.info.valid_bins):
                bins.append(index)
                phs.append(buf.data[index])
            print(len(phs))
        return(bins,np.array(phs))

    def reset_pulse_height_spectrum(self,tube_number):
        RJ45_port=math.floor((tube_number-1)/16)
        sdk=self.sdk_list[RJ45_port]
        tube_number_in_port=int((tube_number-1)-RJ45_port*16)
        spectrum_channel="Spectrum_"+str(tube_number_in_port)
        sdk.ExecuteCommand("board0:/MMCComponents/" +   spectrum_channel  +".reset", "")
        sdk.ExecuteCommand("board0:/MMCComponents/" + spectrum_channel  +".start", "")
      
    def configure_data_read_out(self):
        # called again at every acquisition start : without this the buffers allocated by the
        # previous acquisitions pile up in the list (and are leaked)
        self.custom_packet_buffer_list=[]
        board_node = "board0" if config.hardware == "DT1260" else "board0list"
        for i,sdk in enumerate(self.sdk_list):
            sdk.SetParameterString(f"{board_node}:/MMCComponents/{self.custom_packet}.thread","false")
            sdk.SetParameterString(f"{board_node}:/MMCComponents/{self.custom_packet}.acq_mode","non-blocking")
            if config.hardware == "DT1260":
                sdk.SetParameterString(f"{board_node}:/MMCComponents/{self.custom_packet}.check_align_word", "check_align_word")
                sdk.SetParameterString(f"{board_node}:/MMCComponents/{self.custom_packet}.data_processing", "decode")
            if config.chatty:
                res, v = sdk.GetParameterString(f"{board_node}:/MMCComponents/{self.custom_packet}.acq_mode")
                print("acq_mode =", v)
            # Allocate CP buffer
            if config.chatty:
                print("\n --- Allocating CP buffer:")
            alloc_size = self.custom_packet_buffer_size if config.hardware == "DT1260" else self.custom_packet_buffer_size*10
            res, buf_cus = sdk.AllocateBuffer(f"{board_node}:/MMCComponents/{self.custom_packet}", alloc_size)
            self.custom_packet_buffer_list.append(buf_cus)
            if config.chatty:
                if res != 0:
                    print("Failed to allocate CP buffer")
                    exit(1)
                else:
                    print(" - CP buffer allocated successfully")

    def start_data_read_out(self):
        board_node = "board0" if config.hardware == "DT1260" else "board0list"
        for i,sdk in enumerate(self.sdk_list):
            res = sdk.ExecuteCommand(f"{board_node}:/MMCComponents/{self.custom_packet}.start", "")
        return time.time()

    def stop_data_read_out(self):
        board_node = "board0" if config.hardware == "DT1260" else "board0list"
        for i,sdk in enumerate(self.sdk_list):
            res = sdk.ExecuteCommand(f"{board_node}:/MMCComponents/{self.custom_packet}.stop", "")
        return time.time()


    def read_data(self):

        # The data words coming from the custom packet are byte-swapped
        # with respect to the way we want to interpret the 32-bit values.
        #
        # Example:
        #     0x24000000  ->  0x00000024
        #
        # This is equivalent to reversing the four bytes of a 32-bit word.
        def swap32(x):
            return ((x & 0xFF) << 24) | \
                ((x & 0xFF00) << 8) | \
                ((x & 0xFF0000) >> 8) | \
                ((x >> 24) & 0xFF)

        # Lists containing the decoded information for all events
        # read from all connected boards / RJ45 ports.
        timestamp_list = []
        channel_list = []
        energy_A_list = []
        energy_B_list = []

        # Keep track of when each ReadData() call was performed.
        read_time_list = []

        board_node = "board0" if config.hardware == "DT1260" else "board0list"
   
        # Read data from each connected SDK / board.
        for i, sdk in enumerate(self.sdk_list):
            res_cus, buf = sdk.ReadData(
                f"{board_node}:/MMCComponents/{self.custom_packet}",
                self.custom_packet_buffer_list[i]
            )

            # Time at which this buffer was read.
            read_time_list.append(time.time())

            # Number of valid events contained in the buffer.
            valid = int(buf.info.valid_data)

            if config.chatty:
                # This function runs frequently in the read-out thread,
                # so only print this when explicitly requested.
                print('######## Buffer size : ' + str(valid))

            # Decode each event contained in the buffer.
            #
            # Each event consists of 5 x 32-bit words = 20 bytes:
            #
            #   word 0 : TOF high 32 bits
            #   word 1 : TOF low  32 bits
            #   word 2 : channel / metadata
            #   word 3 : energy A + energy B
            #   word 4 : other data (currently not used)
            #
            # The timestamp is a 64-bit free-running counter running
            # at 125 MHz. It is split into two 32-bit words.
            for evt in range(valid):

                if config.hardware == "DT1260":
                    word1 = buf.data[evt].row[1]
                    word2 = buf.data[evt].row[2]
                    energy_A = word2 & 0xFFFF
                    energy_B = word1 & 0xFFFF
                    channel = 0
                    timestamp_seconds = 0
                else:
                    # ---------------------------------------------------------
                    # WORD 0 + WORD 1 : 64-bit timestamp
                    # ---------------------------------------------------------

                    # Get the two raw 32-bit words from the packet.
                    # The mask guarantees that we are dealing with unsigned
                    # 32-bit values.
                    w0_raw = buf.data[evt].row[0] & 0xFFFFFFFF
                    w1_raw = buf.data[evt].row[1] & 0xFFFFFFFF

                    # Correct the byte order.
                    #
                    # w0 contains the upper 32 bits of the timestamp.
                    # w1 contains the lower 32 bits.
                    tof1 = swap32(w0_raw)
                    tof2 = swap32(w1_raw)

                    # Reconstruct the complete 64-bit timestamp:
                    #
                    #       [  tof1  ][  tof2  ]
                    #       upper 32   lower 32
                    #
                    # The shift moves tof1 into the upper half before
                    # combining it with tof2.
                    timestamp = (tof1 << 32) | tof2

                    # The timestamp counter runs at 125 MHz, i.e. there are
                    # 125,000,000 timestamp counts per second.
                    timestamp_seconds = timestamp / 125e6


                    # ---------------------------------------------------------
                    # WORD 2 : channel number
                    # ---------------------------------------------------------

                    # Correct the byte order of word 2.
                    w2 = swap32(buf.data[evt].row[2])

                    # The channel number is stored in bits 8-15 of w2.
                    #
                    #   w2 >> 8     -> move bits 8-15 to bits 0-7
                    #   & 0xFF      -> keep only those 8 bits
                    channel = (w2 >> 8) & 0xFF


                    # ---------------------------------------------------------
                    # WORD 3 : energy A and energy B
                    # ---------------------------------------------------------

                    # Correct the byte order of word 3.
                    w3 = swap32(buf.data[evt].row[3])

                    # After byte swapping, word 3 contains two 16-bit values:
                    #
                    #       [ energy_B ][ energy_A ]
                    #          16 bits     16 bits
                    #
                    # The lower 16 bits contain energy A.
                    energy_A = w3 & 0xFFFF

                    # Shift the upper 16 bits down and keep them.
                    energy_B = (w3 >> 16) & 0xFFFF


                    # ---------------------------------------------------------
                    # GLOBAL CHANNEL NUMBER
                    # ---------------------------------------------------------

                    # Each SDK / RJ45 port handles a group of 16 channels.
                    #
                    # i = 0  -> channels  0 ... 15
                    # i = 1  -> channels 16 ... 31
                    #
                    # Therefore add 16*i to obtain the global channel number.
                    channel = channel + 16 * i


                # ---------------------------------------------------------
                # Store the decoded event
                # ---------------------------------------------------------

                channel_list.append(channel)
                energy_A_list.append(energy_A)
                energy_B_list.append(energy_B)
                timestamp_list.append(timestamp_seconds)

        # Return all decoded events.
        #
        # np.mean(read_time_list) gives the average wall-clock time at
        # which the buffers were read.
        return (
            timestamp_list,
            channel_list,
            energy_A_list,
            energy_B_list,
            np.mean(read_time_list)
        )


    # def read_data(self):
    #     def swap32(x):
    #         return ((x & 0xFF) << 24) | \
    #             ((x & 0xFF00) << 8) | \
    #             ((x & 0xFF0000) >> 8) | \
    #             ((x >> 24) & 0xFF)
    #     timestamp_list=[]
    #     channel_list=[]
    #     energy_A_list=[]
    #     energy_B_list=[]
    #     read_time_list=[]
    #     board_node = "board0" if config.hardware == "DT1260" else "board0list"
    #     for i,sdk in enumerate(self.sdk_list):
    #         res_cus, buf = sdk.ReadData(f"{board_node}:/MMCComponents/{self.custom_packet}",self.custom_packet_buffer_list[i])
    #         read_time_list.append(time.time())
    #         valid = int(buf.info.valid_data)
    #         if config.chatty:
    #             # never print unconditionally here : this runs in the read-out thread, several
    #             # hundred times per second, and console output would throttle the read-out
    #             print('######## Buffer size : '+ str(valid))
    #         for evt in range(valid):
    #             if config.hardware == "DT1260":
    #                 word1 = buf.data[evt].row[1]
    #                 word2 = buf.data[evt].row[2]
    #                 energy_A = word2 & 0xFFFF
    #                 energy_B = word1 & 0xFFFF
    #                 channel = 0
    #             else:
    #                 #w0 = swap32(buf.data[evt].row[0])
    #                 #w1 = swap32(buf.data[evt].row[1])
    #                 w2 = swap32(buf.data[evt].row[2])
    #                 w3 = swap32(buf.data[evt].row[3])
    #                 #timestamp = (w1 << 32) | w0
    #                 channel   = (w2 >> 8) & 0xFF
    #                 energy_A  = w3 & 0xFFFF
    #                 energy_B  = (w3 >> 16) & 0xFFFF
    #             # shift channel number to the right tube number (for multiple RJ45 ports)
    #             channel = channel + 16*i
    #             #print(f"Event {evt}: Channel {channel}, Energy A {energy_A}, Energy B {energy_B}")
    #             #timestamp_list.append(timestamp)
    #             channel_list.append(channel)
    #             energy_A_list.append(energy_A)
    #             energy_B_list.append(energy_B)
                
        
    #     return(channel_list,energy_A_list,energy_B_list,np.mean(read_time_list))


    def disconnect(self):

        def is_reachable(ip):
            try:
                result = subprocess.run(
                    ["ping", "-n", "1", "-w", "1000", ip],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL
                )
                return result.returncode == 0
            except Exception as e:
                print(f"Ping error for {ip}: {e}")
                return False

        def reboot_all_r5560():
            for ip in config.IP:
                print(f"Checking {ip} ...")

                if is_reachable(ip):
                    print(f"{ip} reachable, rebooting")
                    reboot_r5560(ip)
                else:
                    print(f"{ip} not reachable, skipping reboot")


        def reboot_r5560(ip_address="10.128.0.50"):
            """
            Reboot R5560 through SSH.
            The SSH connection will normally close because the device reboots.
            """

            print("\n===================================")
            print(" Reboot procedure started")
            print("===================================")

            ssh_command = [
                "ssh",
                "-o", "HostKeyAlgorithms=+ssh-rsa",
                f"root@{ip_address}",
                "/bin/busybox reboot"
            ]

            print(f"Executing SSH command: {' '.join(ssh_command)}")

            try:
                print("\nSending reboot command...")

                result = subprocess.run(
                    ssh_command,
                    capture_output=True,
                    text=True,
                    timeout=10
                )


                if result.stdout:
                    print("STDOUT:")
                    print(result.stdout)

                if result.stderr:
                    print("STDERR:")
                    print(result.stderr)

                # Normally SSH exits with an error because reboot closes the socket
                if "Connection to" in result.stderr and "closed" in result.stderr:
                    print("R5560 reboot initiated successfully")

                elif result.returncode == 0:
                    print("R5560 reboot command completed")

                else:
                    print("WARNING: reboot command may have failed")


            except subprocess.TimeoutExpired:
                # This is actually a good sign:
                # the device may have rebooted while SSH was waiting
                print("SSH timeout")
                print("Assuming R5560 is rebooting")

            except Exception as e:
                print("Unexpected error during reboot:")
                print(e)

            print("===================================")
            print(" Reboot procedure finished")
            print("===================================\n")

                    

        print("Disconnecting SciSDK")
        for i,sdk in enumerate(self.sdk_list):
            err = sdk.DetachDevice("board0")
            print("DetachDevice returned:", err)

            err = sdk.FreeLib()
            print("FreeLib returned:", err)

        print("Rebooting R5560 boards")
        reboot_all_r5560()