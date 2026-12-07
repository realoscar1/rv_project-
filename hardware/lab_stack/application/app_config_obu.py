#!/usr/bin/env python
# #####################################################################################################
# APP CONFIGURATION PARAMETERS -
#######################################################################################################


#------------------------------------------------------------------------------------------
#include here any specific configuration of the application
#------------------------------------------------------------------------------------------

#-----------------------------------------------------------------------------------------
# Car control
#-----------------------------------------------------------------------------------------
#definir aqui a informacao necessaria à configuracao duma OBU
warm_up_time = 10

# Por exemplo: parametros do movimento. 
movement_update_time = 1

# Steering calibration: time for half the steering travel (seconds).
# Starting estimates only; calibrate with the car stationary and wheels lifted.
steering_left_half_time = 0.20
steering_right_half_time = 0.20
steering_pwm = 100


